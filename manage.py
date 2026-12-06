"""
AutoProdcaster - Command-Line Management Utility
Usage:
    python manage.py studio        # Start Executive Management Web Studio & open browser
    python manage.py scan          # Trigger an immediate broadcast scan cycle
    python manage.py status        # Display database records, pending stories, and service health
    python manage.py sidecar       # Run continuous 1-hour scheduled sidecar loop
    python manage.py review        # Terminal-based interactive HITL review queue
"""

import logging
import os
import sys
import json
import time
import sqlite3
import argparse
import webbrowser
from pathlib import Path
from typing import List, Optional

# Add project root to sys.path
root_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(root_dir))

from src.webhook_server import get_db_connection, init_db, publish_to_ayrshare, DATABASE_PATH
from src.pipeline import execute_broadcast_cycle, run_scheduled_sidecar


def cmd_status():
    """Print system status, database KPIs, and integration states."""
    init_db()
    with get_db_connection() as conn:
        pub_counts = {}
        for s in ["published", "partial", "simulated", "rendered", "blocked", "failed"]:
            row = conn.execute("SELECT COUNT(*) as c FROM posts WHERE publish_status = ?", (s,)).fetchone()
            pub_counts[s] = row["c"]
        total = conn.execute("SELECT COUNT(*) as c FROM posts").fetchone()["c"]

    publish_mode = os.getenv("PUBLISH_MODE", "simulate").upper()
    meta_ok = bool(os.getenv("META_PAGE_ACCESS_TOKEN") and len(os.getenv("META_PAGE_ACCESS_TOKEN", "")) > 20)
    threads_ok = bool(os.getenv("THREADS_ACCESS_TOKEN") and len(os.getenv("THREADS_ACCESS_TOKEN", "")) > 10)
    tiktok_ok = bool(os.getenv("TIKTOK_ACCESS_TOKEN") and len(os.getenv("TIKTOK_ACCESS_TOKEN", "")) > 10)
    r2_ok = bool(os.getenv("CLOUDFLARE_R2_ACCESS_KEY_ID") and len(os.getenv("CLOUDFLARE_R2_ACCESS_KEY_ID", "")) > 10)
    gemini_ok = bool(os.getenv("GEMINI_API_KEY") and "YOUR_GEMINI" not in os.getenv("GEMINI_API_KEY", ""))

    print("\n" + "=" * 65)
    print("  AI TECH BROADCASTER — AUTONOMOUS SYSTEM STATUS & METRICS")
    print("=" * 65)
    print(f"  - Database:             {DATABASE_PATH}")
    print(f"  - Total Candidates:     {total}")
    print(f"  - Published (Live):     {pub_counts.get('published', 0)}")
    print(f"  - Partial Published:    {pub_counts.get('partial', 0)}")
    print(f"  - Simulated Broadcasts: {pub_counts.get('simulated', 0)}")
    print(f"  - Rendered (Ready):     {pub_counts.get('rendered', 0)}")
    print(f"  - Blocked by Gate:      {pub_counts.get('blocked', 0)}")
    print(f"  - Failed / Retrying:    {pub_counts.get('failed', 0)}")
    print("-" * 65)
    print(f"  * Runtime Mode:         [{publish_mode}]")
    print(f"  * Director (Gemini):    {'[LIVE API]' if gemini_ok else '[HEURISTIC CURATOR]'}")
    print(f"  * Meta (FB & IG):       {'[CONFIGURED (LIVE)]' if meta_ok else '[SIMULATED AUTONOMOUS]'}")
    print(f"  * Threads API:          {'[CONFIGURED (LIVE)]' if threads_ok else '[SIMULATED AUTONOMOUS]'}")
    print(f"  * TikTok Posting v2:    {'[CONFIGURED (LIVE)]' if tiktok_ok else '[SIMULATED AUTONOMOUS]'}")
    print(f"  * Cloudflare R2 CDN:    {'[CONFIGURED (LIVE)]' if r2_ok else '[LOCAL STAGING]'}")
    print("=" * 65 + "\n")


def cmd_scan(target_format: str = "all", force: bool = False):
    """Run an immediate broadcast cycle."""
    init_db()
    if force:
        lock_path = root_dir / "storage" / ".cycle.lock"
        if lock_path.exists():
            try:
                lock_path.unlink()
                print("⚡ Force-cleared cycle lock file.")
            except Exception:
                pass

    print(f"\n[Broadcaster] Launching immediate broadcast cycle (format: {target_format})...")
    res = execute_broadcast_cycle(target_format=target_format)
    if res:
        if res.get("status") == "locked":
            print("\n⚠️ Broadcast cycle already running in background (cycle locked).")
            print("💡 The background sidecar daemon is actively synthesizing and dispatching content right now.")
            print("   Please wait 30-60 seconds for the active cycle to complete, or run:")
            print("   'python manage.py watch' to monitor in real-time, or 'python manage.py feed' to view results.\n")
            return
        print("\n✅ Broadcast cycle completed successfully!")
        if "dispatch_result" in res:
            d = res["dispatch_result"]
            print(f"Post #{d.get('post_id')} Dispatch Outcome: {str(d.get('overall')).upper()}")
            for r in d.get("results", []):
                print(f"  * {r.get('platform', '').capitalize()}: {r.get('status')} ({r.get('mode')}) - ID: {r.get('remote_id') or r.get('error_code')}")
        elif "dispatch_results" in res:
            for d in res["dispatch_results"]:
                print(f"Post #{d.get('post_id')} Dispatch Outcome: {str(d.get('overall')).upper()}")
                for r in d.get("results", []):
                    print(f"  * {r.get('platform', '').capitalize()}: {r.get('status')} ({r.get('mode')}) - ID: {r.get('remote_id') or r.get('error_code')}")
    else:
        print("\nℹ️ No new qualified stories in this cycle.")


def cmd_doctor():
    """Run comprehensive system health, dependency, and platform configuration diagnostics."""
    from src import agent_reach_client, freevideo_client, platform_connect

    print("\n" + "=" * 65)
    print("  AI TECH BROADCASTER — DIAGNOSTIC HEALTH CHECK (DOCTOR)")
    print("=" * 65)

    all_passed = True

    # 1. Python Version Check
    py_ver = sys.version_info
    if py_ver >= (3, 10):
        print(f"  [PASS] Python Version: {py_ver.major}.{py_ver.minor}.{py_ver.micro}")
    else:
        print(f"  [FAIL] Python Version: {py_ver.major}.{py_ver.minor}.{py_ver.micro} (Requires >= 3.10)")
        all_passed = False

    # 2. Dependency Imports
    deps = [
        ("httpx", "HTTP Client"),
        ("fastapi", "API Server"),
        ("PIL", "Pillow Imaging"),
        ("edge_tts", "Neural Audio Engine"),
        ("bs4", "BeautifulSoup4 Scraper"),
        ("dotenv", "Dotenv Config"),
        ("imageio_ffmpeg", "FFmpeg Binary Binding"),
    ]
    for mod, label in deps:
        try:
            __import__(mod)
            print(f"  [PASS] Dependency: {label} ({mod})")
        except ImportError:
            print(f"  [FAIL] Dependency: {label} ({mod}) is missing")
            all_passed = False

    # 3. Environment & Platform Configuration Diagnostics (zero YouTube)
    pub_mode = os.getenv("PUBLISH_MODE", "simulate").lower()
    print(f"  [INFO] Active Publish Mode: {pub_mode.upper()}")

    platform_results = platform_connect.check_all(live_ping=False)
    print("\n" + platform_connect.format_status_table(platform_results) + "\n")

    if pub_mode == "live":
        for req_plat in ("facebook", "instagram", "threads", "tiktok", "gemini"):
            entry = platform_results.get(req_plat, {})
            if not (entry.get("configured") and entry.get("valid")):
                print(f"  [FAIL] Platform {req_plat} is not configured for LIVE mode")
                all_passed = False

    reach_available = agent_reach_client.is_available()
    if reach_available:
        print("  [PASS] Agent-Reach Tier-A CLI (web, github): AVAILABLE (no browser)")
    else:
        print("  [WARN] Agent-Reach Tier-A CLI: UNAVAILABLE (falling back to HTTP web_fetch)")

    fv_configured = freevideo_client.is_configured()
    if fv_configured:
        print("  [PASS] FreeVideo Remote GPU Client: CONFIGURED")
    else:
        print("  [INFO] FreeVideo Remote GPU Client: OPTIONAL / OFFLINE (local CPU synthesis active)")

    # 4. Storage & DB Schema Check
    db_file = root_dir / "storage" / "published_history.db"
    if db_file.exists():
        try:
            with sqlite3.connect(db_file) as conn:
                cols = [r[1] for r in conn.execute("PRAGMA table_info(posts)").fetchall()]
                required_cols = ["publish_status", "publish_results_json", "publish_attempts", "last_error", "content_hash"]
                missing = [c for c in required_cols if c not in cols]
                if not missing:
                    row_cnt = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
                    print(f"  [PASS] Database Schema: Validated ({row_cnt} post rows in storage)")
                else:
                    print(f"  [FAIL] Database Schema: Missing columns: {missing}")
                    all_passed = False
        except Exception as dbe:
            print(f"  [FAIL] Database Access: {dbe}")
            all_passed = False
    else:
        print(f"  [WARN] Database File: Not initialized yet at {db_file}")

    # 5. Staging Directories
    staging_dir = root_dir / "storage" / "staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    print(f"  [PASS] Local Staging Directory: {staging_dir} ready")

    print("=" * 65)
    if all_passed:
        print("  DIAGNOSTIC SUMMARY: ALL CORE CHECKS PASSED SUCCESSFULLY")
    else:
        print("  DIAGNOSTIC SUMMARY: SYSTEM HAS WARNINGS/FAILURES (REVIEW ABOVE)")
    print("=" * 65 + "\n")
    return 0 if all_passed else 1



def cmd_review():
    """Terminal-based interactive review queue."""
    init_db()
    with get_db_connection() as conn:
        rows = conn.execute("SELECT * FROM posts WHERE approval_status = 'pending' ORDER BY id ASC").fetchall()

    if not rows:
        print("\n✨ Review Queue is empty! No stories currently awaiting authorization.\n")
        return

    print(f"\nFound {len(rows)} pending story(ies) in review queue:\n")
    for r in rows:
        post = dict(r)
        print("=" * 65)
        print(f"Post ID: #{post['id']} | Format: {post['format_type'].upper()}")
        print(f"Headline: {post['headline']}")
        print(f"Source:   {post['source_url']}")
        print(f"Asset:    {post.get('media_url', 'None')}")
        print("-" * 65)
        print(f"Hook (0-3s):   \"{post.get('hook_narration')}\"")
        print(f"Body (4-30s):  \"{post.get('body_narration')}\"")
        print(f"Debate CTA:    \"{post.get('call_to_action')}\"")
        print("=" * 65)

        choice = input("Authorize action: [A]pprove & Publish Globally | [D]iscard | [S]kip: ").strip().lower()
        if choice == "a":
            with get_db_connection() as conn:
                pub_res = publish_to_ayrshare(post)
                ayr_id = pub_res.get("id", str(int(time.time())))
                conn.execute(
                    "UPDATE posts SET approval_status = 'published', published_at = CURRENT_TIMESTAMP, ayrshare_post_id = ? WHERE id = ?",
                    (ayr_id, post["id"])
                )
                conn.commit()
            print(f"✅ Post #{post['id']} PUBLISHED GLOBALLY via Ayrshare!\n")
        elif choice == "d":
            with get_db_connection() as conn:
                conn.execute("UPDATE posts SET approval_status = 'discarded', notes = 'Discarded via manage.py' WHERE id = ?", (post["id"],))
                conn.commit()
            print(f"❌ Post #{post['id']} DISCARDED.\n")
        else:
            print("Skipped.\n")


def cmd_studio(port: int = 8080):
    """Start the Executive Management Studio web server and launch browser."""
    import uvicorn
    from src.webhook_server import app

    url = f"http://localhost:{port}/"
    print("\n" + "=" * 65)
    print(f"  LAUNCHING AI TECH BROADCASTER — EXECUTIVE MANAGEMENT STUDIO")
    print(f"  URL: {url}")
    print("=" * 65)

    # Open browser after short delay
    def open_browser():
        time.sleep(1.5)
        webbrowser.open(url)

    import threading
    threading.Thread(target=open_browser, daemon=True).start()

    uvicorn.run(app, host=os.getenv("WEBHOOK_HOST", "127.0.0.1"), port=port)


def cmd_telegram_detect():
    """Poll Telegram getUpdates to automatically capture CHAT_ID and save to config/.env."""
    import httpx, re
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token or "Example" in token:
        print("[Error] Please configure TELEGRAM_BOT_TOKEN in config/.env first.")
        return

    print(f"\nListening for updates on bot @Gasprovbot (Token: {token[:12]}...)...")
    print("Action required: Open Telegram, search for your bot, and send /start or any message!")
    print("Waiting up to 45 seconds for your message...\n")

    for i in range(15):
        try:
            res = httpx.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=10.0)
            if res.status_code == 200:
                data = res.json()
                updates = data.get("result", [])
                if updates:
                    last_msg = updates[-1].get("message") or updates[-1].get("channel_post")
                    if last_msg:
                        chat = last_msg.get("chat", {})
                        chat_id = str(chat.get("id"))
                        chat_title = chat.get("title") or chat.get("username") or chat.get("first_name", "Unknown")
                        print(f"[SUCCESS] Detected Telegram Chat ID: {chat_id} ({chat_title})")

                        # Update config/.env
                        env_file = root_dir / "config" / ".env"
                        if env_file.exists():
                            content = env_file.read_text(encoding="utf-8")
                            content = re.sub(r"TELEGRAM_CHAT_ID=.*", f"TELEGRAM_CHAT_ID={chat_id}", content)
                            env_file.write_text(content, encoding="utf-8")
                            print(f"[UPDATED] Saved TELEGRAM_CHAT_ID={chat_id} to config/.env!")

                        # Send a test confirmation message to Telegram
                        httpx.post(
                            f"https://api.telegram.org/bot{token}/sendMessage",
                            json={"chat_id": chat_id, "text": "🤖 AI Tech Broadcaster HITL Gate connected successfully!"},
                            timeout=10.0
                        )
                        print("[SENT] Sent test confirmation message to your Telegram!\n")
                        return
        except Exception as e:
            pass
        time.sleep(3)
        sys.stdout.write(".")
        sys.stdout.flush()

    print("\n[TIMEOUT] No messages received yet. Please make sure to search for @Gasprovbot in Telegram and send a message, then run: python manage.py telegram-id")


def cmd_watch(once: bool = False):
    """Live Terminal Command Center: monitors daemon heartbeat, recent broadcasts, and live links."""
    init_db()
    c_green = "\033[92m"
    c_cyan = "\033[96m"
    c_yellow = "\033[93m"
    c_red = "\033[91m"
    c_bold = "\033[1m"
    c_reset = "\033[0m"

    while True:
        # Clear screen on ANSI terminals if running interactive loop
        if not once and sys.stdout.isatty():
            sys.stdout.write("\033[2J\033[H")

        brain_model = os.getenv("DIRECTOR_MODEL", "gemini-3.8-flash")
        thinking_level = os.getenv("GEMINI_THINKING_LEVEL", "high").upper()
        mode = os.getenv("PUBLISH_MODE", "simulate").upper()

        print(f"{c_bold}{c_cyan}========================================================================={c_reset}")
        print(f"{c_bold}  AI TECH BROADCASTER — LIVE TERMINAL OBSERVABILITY CENTER{c_reset}")
        print(f"  Brain: {c_green}[{brain_model} ({thinking_level} EFFORT)]{c_reset} | Mode: {c_yellow}[{mode}]{c_reset}")
        print(f"{c_bold}{c_cyan}========================================================================={c_reset}\n")

        with get_db_connection() as conn:
            rows = conn.execute(
                "SELECT id, format_type, headline, publish_status, last_error, publish_results_json, created_at "
                "FROM posts ORDER BY id DESC LIMIT 6"
            ).fetchall()

        if not rows:
            print("  No broadcast history yet. Run 'python manage.py broadcast --instant' to start!\n")
        else:
            for r in rows:
                p_id = r["id"]
                fmt = (r["format_type"] or "POST").upper()
                status = (r["publish_status"] or "UNKNOWN").upper()
                title = (r["headline"] or "Untitled")[:55]
                time_str = r["created_at"] or ""

                if status in ("PUBLISHED", "SIMULATED", "PASSED"):
                    status_badge = f"{c_green}[{status}]{c_reset}"
                elif status in ("BLOCKED", "FAILED"):
                    status_badge = f"{c_red}[{status}]{c_reset}"
                else:
                    status_badge = f"{c_yellow}[{status}]{c_reset}"

                print(f"{c_bold}#{p_id}{c_reset} [{fmt:5}] {status_badge} {c_bold}{title}{c_reset} ({time_str})")

                # Parse publish outcomes / URLs
                res_json = r["publish_results_json"]
                links = []
                if res_json:
                    try:
                        results = json.loads(res_json)
                        for res in results:
                            plat = res.get("platform", "").capitalize()
                            p_stat = res.get("status", "")
                            url = res.get("permalink") or ""
                            if url:
                                links.append(f"{plat}: {c_cyan}{url}{c_reset}")
                            elif p_stat == "simulated":
                                links.append(f"{plat}: {c_yellow}(simulated){c_reset}")
                            elif p_stat == "skipped":
                                links.append(f"{plat}: {c_reset}(skipped){c_reset}")
                    except Exception:
                        pass

                if links:
                    print(f"   ↳ Links: {' | '.join(links)}")
                elif r["last_error"]:
                    print(f"   ↳ Reason: {c_red}{r['last_error'][:80]}{c_reset}")
                print()

        print(f"{c_bold}-------------------------------------------------------------------------{c_reset}")
        print("Commands: 'python manage.py broadcast --instant' | 'python manage.py repair' | 'python manage.py optimize-profile'")
        if once:
            break
        print(f"\nAuto-refreshing in 5s... (Press Ctrl+C to exit)")
        try:
            time.sleep(5)
        except KeyboardInterrupt:
            print("\nExiting monitor.")
            break


def cmd_feed(limit: int = 10):
    """Display a clean history table of recent posts with Judge outcomes and platform URLs."""
    init_db()
    c_green = "\033[92m"
    c_cyan = "\033[96m"
    c_red = "\033[91m"
    c_reset = "\033[0m"

    print(f"\n=== AI TECH BROADCASTER — RECENT POST FEED (LAST {limit}) ===")
    with get_db_connection() as conn:
        rows = conn.execute(
            "SELECT id, format_type, headline, source_url, publish_status, last_error, publish_results_json, created_at "
            "FROM posts ORDER BY id DESC LIMIT ?",
            (limit,)
        ).fetchall()

    for r in rows:
        st = (r["publish_status"] or "UNKNOWN").upper()
        color = c_green if st in ("PUBLISHED", "SIMULATED") else (c_red if st in ("BLOCKED", "FAILED") else c_reset)
        print(f"\n#{r['id']} [{r['format_type'].upper()}] {color}[{st}]{c_reset} {r['headline']}")
        print(f"  Source: {r['source_url']}")
        if r["publish_results_json"]:
            try:
                results = json.loads(r["publish_results_json"])
                for res in results:
                    url = res.get("permalink") or f"({res.get('status')})"
                    print(f"  • {res.get('platform', '').capitalize()}: {c_cyan}{url}{c_reset}")
            except Exception:
                pass
        if r["last_error"]:
            print(f"  • Blocked Reason: {r['last_error']}")
    print()


def cmd_optimize_profile(platform: str = "all", apply: bool = False):
    """Generate and apply optimized bios and descriptions for social accounts."""
    from src.profile_manager import generate_optimized_profiles, apply_profile_updates
    c_cyan = "\033[96m"
    c_green = "\033[92m"
    c_bold = "\033[1m"
    c_reset = "\033[0m"

    print(f"\n{c_bold}{c_cyan}=== SOCIAL MEDIA PROFILE & BIO OPTIMIZER ==={c_reset}")
    profiles = generate_optimized_profiles()

    for plat, data in profiles.items():
        if platform != "all" and platform != plat:
            continue
        print(f"\n{c_bold}📱 {plat.upper()} PROFILE SPECIFICATION:{c_reset}")
        for k, v in data.items():
            print(f"  {c_bold}{k}:{c_reset}\n{v}\n")

    if apply:
        print(f"{c_bold}Applying updates via live APIs...{c_reset}")
        res = apply_profile_updates(profiles_data=profiles, platform=platform, dry_run=False)
        print(f"Outcome: {json.dumps(res, indent=2)}")
    else:
        print(f"{c_green}Tip: Run 'python manage.py optimize-profile --apply' to update Telegram & Facebook live!{c_reset}\n")


def cmd_repair():
    """Run Reach Diagnostic and Autonomous Repair Engine to extract learned rules."""
    from src.repair_engine import run_repair_cycle
    c_cyan = "\033[96m"
    c_green = "\033[92m"
    c_bold = "\033[1m"
    c_reset = "\033[0m"

    print(f"\n{c_bold}{c_cyan}=== AUTONOMOUS REPAIR & AUDIENCE REACH DIAGNOSTIC ENGINE ==={c_reset}")
    res = run_repair_cycle()
    print(f"  - Posts Analyzed:        {res.get('posts_analyzed')}")
    print(f"  - Underperforming Posts: {res.get('underperforming_count')}")
    print(f"  - Viral/Solid Posts:     {res.get('viral_count')}")
    print(f"  - Total Active Rules:    {res.get('total_active_rules')}")
    print(f"\n{c_bold}ACTIVE SELF-CORRECTION KNOWLEDGE BASE (storage/learning_memory.json):{c_reset}")
    for r in res.get("active_rules", []):
        cat = r.get("category", "").upper()
        print(f"  {c_green}[{r.get('rule_id')}][{cat}]{c_reset} {r.get('directive')}")
        print(f"     ↳ {c_cyan}Rationale:{c_reset} {r.get('rationale')} (Confidence: {r.get('confidence')})\n")


def cmd_evaluate(weekly: bool = False, notify: bool = False, apply: bool = False) -> int:
    """Run the evaluator sub-agents now and print where the scorecard was saved."""
    from src.evaluators import run_daily, run_weekly
    card = run_weekly(notify=notify, apply=apply) if weekly else run_daily(notify=notify)
    if card.get("error"):
        print(f"Evaluation failed: {card['error']}")
        return 1
    print(Path(card["report"]).read_text())
    print(f"Saved: {card['report']}")
    return 0


def cmd_growth(snapshot: bool = False) -> int:
    """Show the 90-day plan: followers and 30-day views vs today's target per platform."""
    from src import growth
    if snapshot:
        print(growth.snapshot_accounts())
    print("\n".join(growth.summary_lines(growth.pace())))
    return 0


def cmd_pause(reason: str) -> int:
    from src import ops
    ops.pause(reason or "paused by hand", by="manual")
    print("Publishing paused. The running scheduler stops planning and posting on its next tick.")
    return 0


def cmd_resume() -> int:
    from src import ops
    ops.resume()
    print("Publishing resumed (failure counter reset).")
    return 0


def cmd_digest(include_simulated: bool = False, notify: bool = False) -> int:
    """Build this week's newsletter issue from published posts (Markdown + HTML for Beehiiv)."""
    from src import newsletter
    res = newsletter.build_weekly(include_simulated=include_simulated, notify=notify)
    if res["status"] != "ok":
        print("No published posts in the last 7 days; nothing to send.")
        return 1
    print(f"{res['title']}\n  {res['markdown']}\n  {res['html']}")
    return 0


def cmd_brand_kit() -> int:
    """Write profile images, banners and the copy-paste bio sheet for the new accounts."""
    from src import brand_kit
    problems = brand_kit.limit_problems(brand_kit.profiles())
    written = brand_kit.build()
    for k, v in written.items():
        print(f"  {k:16} {v}")
    if problems:
        print(f"Over the character limit: {problems}")
    return 1 if problems else 0


def cmd_ig_assets() -> int:
    """Render the Instagram 'Start here' carousel and highlight covers (files only; posts nothing)."""
    from src import ig_assets
    out = ig_assets.build_all()
    for p in out["start_here"]["slides"]:
        print(f"  start_here  {p}")
    print(f"  alt texts   {out['start_here']['manifest']}")
    for k, p in out["highlights"].items():
        print(f"  highlight   {k:10} {p}")
    return 0


def cmd_dryrun(fmt: str = "all", url: Optional[str] = None) -> int:
    """Run the real content cycle on one official story; publish nothing; write a review page."""
    from src import dryrun
    print(f"Dry run ({fmt}): forcing simulate, throwaway databases. This calls Gemini (~6-8 calls per format)...")
    summary = dryrun.launch(fmt, url)
    for f, v in (summary.get("formats") or {}).items():
        print(f"  {f:6} {'PASS' if v['passed'] else 'FAIL'}" + ("" if v["passed"] else f"  ({'; '.join(v['problems'])})"))
    if summary.get("error"):
        print(f"  error: {summary['error']}")
    print(f"Review page: {summary.get('index') or summary.get('run_dir')}")
    return 0 if summary.get("ok") else 1


def cmd_llm_check() -> int:
    """One tiny call per model in the writer and judge pools: which ones answer on this key today."""
    from src import llm_client
    models = llm_client._dedup(llm_client.models_for("script") + llm_client.models_for("reality_judge"))
    print(f"Checking {len(models)} models with one small call each (counts in the daily AI budget)...")
    ok = 0
    for m in models:
        if llm_client.model_blocked_until(m):
            print(f"  {m:28s} skipped: already marked out for today")
            continue
        try:
            llm_client.generate_json('Return {"ok": true}', model=m, max_attempts=1, timeout=60.0,
                                     purpose="llm_check", required_keys=("ok",))
            ok += 1
            print(f"  {m:28s} OK")
        except llm_client.LLMError as exc:
            print(f"  {m:28s} {str(exc)[:90]}")
    print(f"{ok}/{len(models)} models answered.")
    return 0 if ok else 1


def cmd_telegram_setup(delete_webhook: bool = False, whoami: bool = False) -> int:
    """Check the brand channel, the bot's rights and the webhook. Never posts anything."""
    from src import telegram_setup as ts
    if whoami:
        res = ts.latest_private_sender()
        if res.get("ok"):
            print(f"Your Telegram user id: {res['user_id']} ({res.get('first_name', '')})")
            print(f"Put this in config/.env:  TELEGRAM_ADMIN_IDS={res['user_id']}")
            return 0
        print(f"Could not find it: {res.get('error')}")
        return 1
    if delete_webhook:
        res = ts.delete_webhook()
        print("Webhook removed: the local scheduler now receives buttons by polling." if res.get("ok")
              else f"Could not remove the webhook: {res.get('error')}")
        return 0 if res.get("ok") else 1
    ok = True
    ch = ts.channel_status()
    if ch.get("ok"):
        print(f"Channel: {ch.get('channel_title')} (@{ch.get('username') or 'private'}, {ch.get('channel_type')})")
        print(f"Bot @{ch.get('bot')}: {ch.get('bot_status')}, can post: {'yes' if ch.get('bot_can_post') else 'NO'}")
        ok = ok and bool(ch.get("bot_can_post"))
    else:
        print(f"Channel: {ch.get('error')}")
        ok = False
    wh = ts.webhook_info()
    if wh.get("ok"):
        print(f"Webhook: {'SET on ' + wh['url_host'] + ' (run --delete-webhook)' if wh['webhook_set'] else 'not set (polling works)'}")
        ok = ok and not wh["webhook_set"]
    else:
        print(f"Webhook: {wh.get('error')}")
        ok = False
    admins = os.getenv("TELEGRAM_ADMIN_IDS", "").strip()
    print(f"Admin ids: {admins or 'NOT SET (send /start to the bot, then run: manage.py telegram-setup --whoami)'}")
    return 0 if ok and admins else 1


def cmd_tiktok_auth(
    code: Optional[str] = None,
    redirect_uri: Optional[str] = None,
    generate_url: bool = False,
    refresh: bool = False,
):
    """Generate TikTok OAuth URL, silently refresh via refresh_token, or exchange authorization code."""
    from src.publisher_tiktok import (
        ensure_tiktok_token,
        exchange_tiktok_code,
        generate_tiktok_auth_url,
    )

    ck = os.getenv("TIKTOK_CLIENT_KEY", "").strip()
    cs = os.getenv("TIKTOK_CLIENT_SECRET", "").strip()
    default_redirect = "https://ai-tech-broadcaster.vercel.app/api/auth/tiktok/callback"
    target_redirect = redirect_uri or default_redirect

    print("\n" + "=" * 65)
    print("  TIKTOK CONTENT POSTING API v2 — OAUTH AUTHENTICATOR")
    print("=" * 65)
    print(f"  • Client Key:    {ck if ck else '[NOT SET]'}")
    print(f"  • Client Secret: {'[CONFIGURED]' if cs else '[NOT SET]'}")
    print(f"  • Redirect URI:  {target_redirect}")
    print("=" * 65 + "\n")

    if not ck or not cs:
        print("❌ Error: TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET must be configured in config/.env first.")
        return

    if refresh:
        from src import platform_connect

        print("🔄 Refreshing TikTok Access Token using TIKTOK_REFRESH_TOKEN...")
        new_tok = ensure_tiktok_token(force_refresh=True)
        tt_res = platform_connect.check_all(live_ping=True).get("tiktok", {})
        print(platform_connect.format_status_table({"tiktok": tt_res}))
        if new_tok and tt_res.get("valid"):
            print("\n✅ TikTok token silently refreshed and verified live!")
            return
        print("\n⚠️ Silent refresh did not return an active token (refresh_token may be revoked/expired).")
        print("Follow the 3-step browser re-authorization below:\n")

    if code:
        import urllib.parse
        code = urllib.parse.unquote(code.strip())  # codes copied from the address bar may be URL-encoded
        print("🔄 Exchanging authorization code for access and refresh tokens...")
        res = exchange_tiktok_code(code, target_redirect)
        if res.get("status") == "success":
            print("✅ TikTok OAuth Authorization Succeeded!")
            print(f"  • Open ID:           {res.get('open_id')}")
            print(f"  • Scopes Granted:    {res.get('scope')}")
            print(f"  • Access Token TTL:  {res.get('expires_in')}s (auto-refreshed daily)")
            print(f"  • Refresh Token TTL: {res.get('refresh_expires_in')}s (valid 365 days)")
            print("\n🎉 Token persisted to storage/tiktok_token.json and config/.env!")
            print("Autonomous TikTok Reel broadcasting is now LIVE and fully enabled.\n")
        else:
            print(f"❌ Token Exchange Failed: {res.get('message') or res}")
            if "response" in res:
                print(f"Response: {res.get('response')}\n")
        return

    # Generate authorization URL
    auth_url = generate_tiktok_auth_url(target_redirect)
    print("📋 STEP 1: Verify this Redirect URI is added in your TikTok Developer App settings:")
    print(f"   {target_redirect}\n")
    print("🔗 STEP 2: Open this URL in your browser to authorize your TikTok account:")
    print(f"   {auth_url}\n")
    print("📥 STEP 3: After authorizing, copy the 'code' parameter from the redirected URL, and run:")
    print(f"   python manage.py tiktok-auth --code <YOUR_CODE> --redirect \"{target_redirect}\"\n")


def cmd_youtube_auth(port: int = 8765, check: bool = False) -> int:
    """One-time YouTube OAuth: opens Google consent, captures the code on 127.0.0.1, saves the refresh token."""
    import secrets
    import webbrowser
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import parse_qs, urlparse

    from src import platform_connect, publisher_youtube as yt

    if check:
        ok, detail = yt.check_channel()
        print(("✅ YouTube connected: " if ok else "❌ YouTube not ready: ") + detail)
        return 0 if ok else 1
    if not (os.getenv("YOUTUBE_CLIENT_ID", "").strip() and os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()):
        print("❌ Set YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET in config/.env first.")
        print("   Google Cloud Console → APIs & Services → enable 'YouTube Data API v3' →")
        print("   Credentials → Create OAuth client ID → Application type: Desktop app.")
        return 2

    redirect = f"http://127.0.0.1:{port}/oauth2callback"
    state = secrets.token_urlsafe(24)
    captured: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = parse_qs(urlparse(self.path).query)
            if q.get("state", [""])[0] != state:
                captured["error"] = "state mismatch (possible forged callback)"
            elif "error" in q:
                captured["error"] = q["error"][0]
            else:
                captured["code"] = q.get("code", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Era of AI: YouTube authorization received. You can close this tab.")

        def log_message(self, *args):  # silence request logging (URL contains the code)
            pass

    server = HTTPServer(("127.0.0.1", port), Handler)
    server.timeout = 300
    url = yt.build_auth_url(redirect, state)
    print("\n🔗 Sign in with the Google account that owns your YouTube channel:")
    print(f"   {url}\n   (opening your browser; waiting up to 5 minutes...)")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    server.handle_request()
    server.server_close()

    if "code" not in captured:
        print(f"❌ Authorization failed: {captured.get('error', 'timed out')}")
        return 1
    res = yt.exchange_code(captured["code"], redirect)
    if not res.get("ok"):
        print(f"❌ Token exchange failed: {res.get('error')}")
        return 1
    platform_connect.update_env_atomic({"YOUTUBE_REFRESH_TOKEN": res["refresh_token"]})
    os.environ["YOUTUBE_REFRESH_TOKEN"] = res["refresh_token"]
    ok, detail = yt.check_channel()
    print("✅ Refresh token saved to config/.env." + (f" Channel: {detail}" if ok else f" (channel check: {detail})"))
    print("   Add 'youtube' to ENABLED_PLATFORMS to start publishing Shorts.")
    return 0


def cmd_tiktok_test(publish: bool = False):
    """Diagnose TikTok connection and optionally test Reel publication."""
    from src.publisher_tiktok import diagnose_tiktok_connection, publish_to_tiktok, ensure_tiktok_token, TIKTOK_API_BASE
    import httpx

    print("\n" + "=" * 65)
    print("  TIKTOK CONTENT POSTING API v2 — LIVE DIAGNOSTIC & TEST")
    print("=" * 65)
    diag = diagnose_tiktok_connection()
    print(f"  • Configured:        {diag.get('configured')}")
    print(f"  • Status:            {diag.get('status_badge')}")
    print(f"  • Account Username:  @{diag.get('username')}")
    print(f"  • Account Nickname:  {diag.get('nickname')}")
    print(f"  • Account Private:   {diag.get('account_is_private')}")
    print(f"  • Sandbox Client:    {diag.get('is_sandbox_key')}")
    print(f"  • Privacy Options:   {', '.join(diag.get('privacy_level_options', []))}")
    print(f"  • Token Health:      {diag.get('expiry_description')}")
    print("-" * 65)

    tok = ensure_tiktok_token()
    if tok:
        with httpx.Client(timeout=10.0) as client:
            headers = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json; charset=UTF-8"}

            # Direct Post probe
            dir_res = client.post(f"{TIKTOK_API_BASE}/post/publish/video/init/", headers=headers, json={
                "post_info": {"title": "Probe", "privacy_level": "SELF_ONLY"},
                "source_info": {"source": "FILE_UPLOAD", "video_size": 10000000, "chunk_size": 10000000, "total_chunk_count": 1}
            })
            if dir_res.status_code == 200:
                print("  [DIRECT POST API]:   AVAILABLE (Ready for direct profile posting)")
            elif "unaudited_client_can_only_post_to_private_accounts" in dir_res.text:
                if not diag.get("account_is_private"):
                    print("  [DIRECT POST API]:   BLOCKED (account is PUBLIC; unaudited apps require a PRIVATE account)")
                else:
                    print("  [DIRECT POST API]:   BLOCKED by unaudited client policy")
            else:
                print(f"  [DIRECT POST API]:   Status {dir_res.status_code} ({dir_res.text[:120]})")

            # Inbox probe
            inb_res = client.post(f"{TIKTOK_API_BASE}/post/publish/inbox/video/init/", headers=headers, json={
                "source_info": {"source": "FILE_UPLOAD", "video_size": 10000000, "chunk_size": 10000000, "total_chunk_count": 1}
            })
            if inb_res.status_code == 200:
                print("  [CREATOR INBOX API]: AVAILABLE (Ready for 1-tap FYP inbox drafts)")
            elif "spam_risk_too_many_pending_share" in inb_res.text:
                print("  [CREATOR INBOX API]: BLOCKED (Pending drafts waiting in TikTok App -> Inbox; clear them to unlock)")
            else:
                print(f"  [CREATOR INBOX API]: Status {inb_res.status_code} ({inb_res.text[:120]})")

    print("=" * 65)

    if not publish:
        print("\n💡 HOW TO MAKE POSTS REACH TIKTOK:")
        if not diag.get("account_is_private"):
            print("  👉 OPTION 1 (Direct Profile Post - Recommended):")
            print("     Open TikTok on phone -> Profile -> Settings and privacy -> Privacy -> turn 'Private account' ON.")
            print("     Then all videos will publish directly to your TikTok profile grid!")
            print("  👉 OPTION 2 (Inbox Draft on Public Account):")
            print("     Open TikTok on phone -> tap Inbox -> System Notifications -> post or discard pending drafts.")
        print("\nTo test publishing an actual video right now, run:")
        print("  python manage.py tiktok-test --publish\n")
        return

    import glob
    staging_videos = sorted(glob.glob("storage/staging/reel_clip_*.mp4"), key=os.path.getmtime, reverse=True)
    if not staging_videos:
        print("❌ No rendered reel MP4 found in storage/staging/. Run './run_autonomous.sh trigger reel' first.")
        return

    video_path = staging_videos[0]
    print(f"\n🚀 Publishing reel to TikTok: {video_path} ({os.path.getsize(video_path)} bytes)...")
    post_rec = {
        "id": 99999,
        "format_type": "reel",
        "headline": "AI Tech Broadcaster Test Reel",
        "captions_json": json.dumps({"short_form": "AI Tech Broadcaster Live TikTok Test #AI #Technology #EraOfAI"}),
        "video_path": video_path
    }
    result = publish_to_tiktok(post_record=post_rec)
    print("\n" + "-" * 65)
    print(f"Outcome Status:  {result.status.upper()}")
    print(f"Remote ID:       {result.remote_id}")
    print(f"Permalink:       {result.permalink}")
    if result.error_code:
        print(f"Error Code:      {result.error_code}")
    if result.error_message:
        print(f"Error Message:   {result.error_message}")
    if result.note:
        print(f"Note:            {result.note}")
    print("-" * 65 + "\n")


def cmd_purge_staging(hours: int = 48, dry_run: bool = False):
    """Purge intermediate staging files older than TTL to conserve disk space."""
    from src.storage_manager import purge_staging_directory, get_staging_metrics
    print("\n" + "=" * 65)
    print("  STAGING STORAGE & CACHE LIFECYCLE MANAGER")
    print("=" * 65)
    metrics = get_staging_metrics()
    print(f"  • Current Staging Files:   {metrics['total_files']}")
    print(f"  • Current Disk Footprint:  {metrics['total_mb']} MB")
    print(f"  • Oldest Asset Age:        {metrics['oldest_age_hours']} hours")
    print(f"  • Purge Cutoff:            {hours} hours")
    print(f"  • Mode:                    {'[DRY-RUN (Simulated)]' if dry_run else '[LIVE PURGE]'}")
    print("-" * 65)

    res = purge_staging_directory(max_age_hours=hours, dry_run=dry_run)
    print(f"  * Deleted Assets:          {res['deleted_count']}")
    print(f"  * Disk Space Freed:        {res['freed_mb']} MB")
    print(f"  * Retained Assets:         {res['retained_count']}")
    print("=" * 65 + "\n")


def cmd_connect(check: bool = False, platform: Optional[str] = None) -> int:
    """Check platform connection health or run interactive credential wizard."""
    from src import platform_connect

    if platform and platform.strip().lower() == "youtube":
        print("YouTube uses its own OAuth flow: run `python manage.py youtube-auth` (or `--check`).", file=sys.stderr)
        return 2

    if check:
        results = platform_connect.check_all()
        if platform:
            key = platform.strip().lower()
            if key not in results:
                print(f"Error: Unsupported platform '{platform}'.", file=sys.stderr)
                return 2
            print(platform_connect.format_status_table({key: results[key]}))
        else:
            print(platform_connect.format_status_table(results))
        return 0

    res = platform_connect.interactive_setup(platform=platform)
    return 0 if res.get("ok") or res.get("cancelled") else 1


def cmd_engage(once: bool = True, simulate: bool = False) -> int:
    """Ingest follower comments and queue Telegram HITL approval cards (never auto-reply)."""
    from src.community_engine import ingest_and_queue_comments
    from src.telegram_reply_gate import send_pending_reply_cards

    _ = once
    init_db()
    ingest_res = ingest_and_queue_comments(allow_simulated=simulate)
    cards = send_pending_reply_cards()
    cards_sent = len([c for c in cards if c.get("ok")])

    print("\n" + "=" * 65)
    print("  COMMUNITY ENGAGEMENT GATE (TELEGRAM APPROVAL ONLY)")
    print("=" * 65)
    print(f"  - Mode:               {os.getenv('COMMUNITY_MODE', 'telegram_approval')}")
    print(f"  - Simulate Enabled:   {simulate}")
    print(f"  - Posts Scanned:      {ingest_res.get('posts_scanned', 0)}")
    print(f"  - Comments Fetched:   {ingest_res.get('comments_fetched', 0)}")
    print(f"  - Queued (pending):   {ingest_res.get('queued', 0)}")
    print(f"  - Duplicates Skipped: {ingest_res.get('duplicates_skipped', 0)}")
    print(f"  - Spam Flagged:       {ingest_res.get('spam_flagged', 0)}")
    print(f"  - VIP Flagged:        {ingest_res.get('vip_flagged', 0)}")
    print(f"  - Cards Dispatched:   {cards_sent}/{len(cards)}")
    print("=" * 65 + "\n")
    return 0


def cmd_insights(
    collect: bool = False,
    heatmap_platform: Optional[str] = None,
    format_type: str = "reel",
) -> int:
    """Collect real platform insights and/or display Chrono Optimizer 7x24 heatmap."""
    from src import chrono_optimizer, insights_collector

    if collect or not heatmap_platform:
        res = insights_collector.collect_recent_insights()
        print("\n=== INSIGHTS COLLECTION SUMMARY ===")
        print(json.dumps(res, indent=2))

    if heatmap_platform:
        print("\n" + chrono_optimizer.format_heatmap_ascii(heatmap_platform, format_type=format_type))

    return 0


def cmd_styles(stats: bool = True) -> int:
    """Display visual style rotation usage & real performance statistics."""
    from src import style_rotator

    _ = stats
    summary = style_rotator.get_style_stats()
    print("\n" + style_rotator.format_style_stats_table(summary) + "\n")
    return 0


def cmd_research(topic: str, limit: int = 5) -> int:
    """Run Tier-A Agent-Reach web + GitHub research (no browser, zero YouTube)."""
    from src import agent_reach_client

    cleaned = (topic or "").strip()
    lower = cleaned.lower()
    if not cleaned:
        print("Error: topic is required.", file=sys.stderr)
        return 2
    if "youtube.com" in lower or "youtu.be" in lower or lower == "youtube":
        print("Error: YouTube channels and URLs are unsupported under the zero-YouTube policy.", file=sys.stderr)
        return 2

    bundle = agent_reach_client.research_topic(cleaned, limit=limit)
    print(json.dumps(bundle, indent=2))
    return 0


def cmd_sources(hours: float = 72.0, limit: int = 25, as_json: bool = False, health: bool = False) -> int:
    """Show the live Lab Radar: ranked fresh AI updates from official lab channels."""
    from src import source_engine

    result = source_engine.harvest(max_age_hours=hours)
    if as_json:
        print(json.dumps({
            "signals": result.signals[:limit],
            "sources": [r.__dict__ for r in result.reports],
        }, indent=2, default=str))
        return 0
    if health:
        print(f"{'SOURCE':32} {'STATUS':6} {'RAW':>4} {'FRESH':>5}  ERROR")
        for r in sorted(result.reports, key=lambda x: (x.ok, x.source_id)):
            print(f"{r.source_id:32} {'OK' if r.ok else 'FAIL':6} {r.raw:>4} {r.fresh:>5}  {r.error}")
        print()
    ok = sum(r.ok for r in result.reports)
    print(f"Lab Radar: {ok}/{len(result.reports)} sources healthy, "
          f"{len(result.signals)} fresh signals (<= {hours:g}h), {len(result.breaking)} breaking\n")
    for s in result.signals[:limit]:
        age = f"{s['age_hours']:.0f}h" if s.get("age_hours") is not None else "new"
        flag = "BREAKING" if s.get("is_breaking") else ""
        print(f"{s['score']:6.1f}  {age:>5}  {s['signal_type']:15} {s['org'][:20]:20} {flag:8} {s['headline'][:90]}")
        print(f"{'':30}{s['url']}")
    return 0


def cmd_brain(plan: bool = False, review: bool = False, send: bool = False, accounts: bool = False) -> int:
    """Editor-in-chief: make/show today's plan, run the weekly review, or show accounts."""
    from src import brain

    if accounts:
        print(json.dumps(brain.tool_accounts(), indent=2, default=str))
        return 0
    if review:
        from src import kpi
        res = kpi.weekly_review(send_telegram=send)
        print(res.get("report") or json.dumps(res, indent=2, default=str))
        return 0
    if plan:
        p = brain.make_plan()
        print(f"\nPlan ({p['mode']}), {len(p['slots'])} slots, budget {p['budget']}")
        print(f"Focus: {p['notes']}\n")
        for s in p["slots"]:
            print(f"  [{s['format']:5}] {s['story']['headline'][:80]}")
            print(f"          {s['story']['org']} | angle: {s['angle'] or '-'} | why: {s['why'][:90]}")
        if p["rejected"]:
            print(f"\nRejected by validation ({len(p['rejected'])}):")
            for r in p["rejected"][:10]:
                print(f"  - #{r.get('story_index')} {r.get('format')}: {r['reason']}")
        return 0
    print(json.dumps(brain.status(), indent=2, default=str))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AutoProdcaster Management CLI")
    subparsers = parser.add_subparsers(dest="command", help="Available management commands")

    subparsers.add_parser("status", help="Show system status and KPIs")
    subparsers.add_parser("doctor", help="Run comprehensive diagnostic health check")

    connect_parser = subparsers.add_parser("connect", help="Check platform credentials or run interactive setup")
    connect_parser.add_argument("--check", action="store_true", help="Print status table without prompting")
    connect_parser.add_argument(
        "--platform",
        choices=["facebook", "instagram", "threads", "tiktok", "x", "telegram", "gemini", "agent_reach", "freevideo"],
        default=None,
        help="Target platform to check or configure",
    )

    engage_parser = subparsers.add_parser("engage", help="Ingest comments and queue Telegram approval cards")
    engage_parser.add_argument("--once", action="store_true", help="Run a single comment ingest & card queue pass")
    engage_parser.add_argument("--simulate", action="store_true", help="Allow simulated comment fixtures when in simulate mode")

    insights_parser = subparsers.add_parser("insights", help="Collect real platform insights and display Chrono heatmaps")
    insights_parser.add_argument("--collect", action="store_true", help="Collect recent live metrics into post_metrics")
    insights_parser.add_argument(
        "--heatmap",
        choices=["facebook", "instagram", "threads", "tiktok", "x", "youtube"],
        default=None,
        help="Render 7x24 Chrono Optimizer ASCII heatmap for platform",
    )
    insights_parser.add_argument(
        "--format",
        choices=["reel", "story", "post"],
        default="reel",
        help="Content format for heatmap (default: reel)",
    )

    styles_parser = subparsers.add_parser("styles", help="Show rotating visual style usage and performance stats")
    styles_parser.add_argument("--stats", action="store_true", help="Print style usage and performance table")

    research_parser = subparsers.add_parser("research", help="Research AI/tech topic via Tier-A web & GitHub channels")
    research_parser.add_argument("topic", nargs="+", help="Topic query to research")
    research_parser.add_argument("--limit", type=int, default=5, help="Max results per channel (default: 5)")

    sources_parser = subparsers.add_parser("sources", help="Show live Lab Radar of fresh AI updates from official sources")
    sources_parser.add_argument("--hours", type=float, default=72.0, help="Max item age in hours (default: 72)")
    sources_parser.add_argument("--limit", type=int, default=25, help="Max signals to print (default: 25)")
    sources_parser.add_argument("--json", action="store_true", help="Print raw JSON")
    sources_parser.add_argument("--health", action="store_true", help="Print per-source health table")

    brain_parser = subparsers.add_parser("brain", help="Editor-in-chief: plan, status, weekly review, accounts")
    brain_parser.add_argument("--plan", action="store_true", help="Build today's content plan now and print it")
    brain_parser.add_argument("--review", action="store_true", help="Run the weekly KPI review")
    brain_parser.add_argument("--send", action="store_true", help="With --review: send the report to the admin Telegram chat")
    brain_parser.add_argument("--accounts", action="store_true", help="Show all platform accounts and their status")

    scan_parser = subparsers.add_parser("scan", help="Run immediate broadcast cycle")
    scan_parser.add_argument("--format", choices=["post", "reel", "story", "all"], default="all", help="Target broadcast format")
    scan_parser.add_argument("--force", action="store_true", help="Force run by clearing any stale cycle locks")

    bcast_parser = subparsers.add_parser("broadcast", help="Trigger instant broadcast and watch in real time")
    bcast_parser.add_argument("--format", choices=["post", "reel", "story", "all"], default="all", help="Target format")
    bcast_parser.add_argument("--instant", action="store_true", default=True, help="Run immediately")
    bcast_parser.add_argument("--force", action="store_true", help="Force run by clearing any stale cycle locks")

    watch_parser = subparsers.add_parser("watch", help="Live terminal dashboard monitor")
    watch_parser.add_argument("--once", action="store_true", help="Print single snapshot without looping")

    feed_parser = subparsers.add_parser("feed", help="View recent broadcast history and clickable URLs")
    feed_parser.add_argument("--limit", type=int, default=10, help="Number of records to show")

    prof_parser = subparsers.add_parser("optimize-profile", help="Generate and apply optimized social bios")
    prof_parser.add_argument("--platform", choices=["all", "telegram", "facebook", "instagram", "threads", "tiktok"], default="all")
    prof_parser.add_argument("--apply", action="store_true", help="Apply updates via live APIs")

    subparsers.add_parser("repair", help="Analyze reach drop-offs and update learning memory")
    subparsers.add_parser("review", help="Review pending stories in terminal")
    subparsers.add_parser("run", help="Run the single scheduler (fast lane + cadences + engage + insights)")
    sidecar_parser = subparsers.add_parser("sidecar", help="Alias of `run` (legacy)")
    sidecar_parser.add_argument("--interval", type=int, default=1, help="Interval in hours (default: 1)")
    cont_parser = subparsers.add_parser("run-continuous", help="Run continuous autonomous background loop")
    cont_parser.add_argument("--interval", type=int, default=1, help="Interval in hours (default: 1)")
    subparsers.add_parser("telegram-id", help="Auto-detect Telegram Chat ID from incoming message")
    ev_parser = subparsers.add_parser("evaluate", help="Run the evaluator sub-agents (daily scorecard or weekly strategy)")
    ev_parser.add_argument("--weekly", action="store_true", help="Run the strategist instead of the daily scorecard")
    ev_parser.add_argument("--notify", action="store_true", help="Send the summary to the admin's private Telegram chat")
    ev_parser.add_argument("--apply", action="store_true", help="Let the strategist apply its bounded format-mix change")
    gr_parser = subparsers.add_parser("growth", help="Followers and views vs the 90-day targets")
    gr_parser.add_argument("--snapshot", action="store_true", help="Read today's follower counts first (read-only)")
    pause_parser = subparsers.add_parser("pause", help="Stop all planning and publishing (data jobs keep running)")
    pause_parser.add_argument("reason", nargs="?", default="")
    subparsers.add_parser("resume", help="Resume publishing after a pause")
    dig_parser = subparsers.add_parser("digest", help="Build the weekly newsletter issue for Beehiiv")
    dig_parser.add_argument("--include-simulated", action="store_true", help="Preview with simulated posts")
    dig_parser.add_argument("--notify", action="store_true", help="Tell the admin's private Telegram chat")
    subparsers.add_parser("brand-kit", help="Build profile images, banners and bios for the new accounts")
    subparsers.add_parser("ig-assets", help="Render the Instagram 'Start here' carousel and highlight covers (no posting)")
    dry_parser = subparsers.add_parser("dryrun", help="Run one real story end-to-end in simulate mode and build a review page")
    dry_parser.add_argument("--format", choices=["reel", "post", "story", "all"], default="all")
    dry_parser.add_argument("--url", help="Official article URL from `manage.py sources` (default: top fresh story)")
    subparsers.add_parser("llm-check", help="One small call per AI model in the pools (shows which answer today)")
    tgs_parser = subparsers.add_parser("telegram-setup", help="Check brand channel, bot rights and webhook (never posts)")
    tgs_parser.add_argument("--delete-webhook", action="store_true", help="Remove the Vercel webhook so local polling works")
    tgs_parser.add_argument("--whoami", action="store_true", help="Show your numeric id after you send /start to the bot")

    tk_parser = subparsers.add_parser("tiktok-auth", help="TikTok OAuth v2 authorization & token exchange")
    tk_parser.add_argument("--code", type=str, help="Authorization code returned by TikTok redirect")
    tk_parser.add_argument("--redirect", type=str, default="https://ai-tech-broadcaster.vercel.app/api/auth/tiktok/callback", help="Redirect URI")
    tk_parser.add_argument("--generate-url", action="store_true", help="Generate authorization URL")
    tk_parser.add_argument("--refresh", action="store_true", help="Silently refresh TikTok access token via TIKTOK_REFRESH_TOKEN")

    yt_parser = subparsers.add_parser("youtube-auth", help="Connect YouTube (one-time OAuth) or --check the connection")
    yt_parser.add_argument("--port", type=int, default=8765, help="Local callback port (default 8765)")
    yt_parser.add_argument("--check", action="store_true", help="Verify the saved token and print the channel")

    tk_test_parser = subparsers.add_parser("tiktok-test", help="Test live TikTok API connection and Reel publication")
    tk_test_parser.add_argument("--publish", action="store_true", help="Publish a live test Reel to TikTok")

    purge_parser = subparsers.add_parser("purge-staging", help="Purge intermediate staging files older than TTL")
    purge_parser.add_argument("--hours", type=int, default=48, help="Max file age in hours (default: 48)")
    purge_parser.add_argument("--dry-run", action="store_true", help="Simulate deletion without unlinking files")

    studio_parser = subparsers.add_parser("studio", help="Start Web Management Studio")
    studio_parser.add_argument("--port", type=int, default=8080, help="Port for Studio Web Server")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "status":
        cmd_status()
    elif args.command == "doctor":
        return cmd_doctor()
    elif args.command == "connect":
        return cmd_connect(check=getattr(args, "check", False), platform=getattr(args, "platform", None))
    elif args.command == "engage":
        return cmd_engage(once=getattr(args, "once", True), simulate=getattr(args, "simulate", False))
    elif args.command == "insights":
        return cmd_insights(
            collect=getattr(args, "collect", False),
            heatmap_platform=getattr(args, "heatmap", None),
            format_type=getattr(args, "format", "reel"),
        )
    elif args.command == "styles":
        return cmd_styles(stats=getattr(args, "stats", True))
    elif args.command == "brain":
        return cmd_brain(plan=args.plan, review=args.review, send=args.send, accounts=args.accounts)
    elif args.command == "sources":
        return cmd_sources(hours=args.hours, limit=args.limit, as_json=args.json, health=args.health)
    elif args.command == "research":
        return cmd_research(" ".join(args.topic), limit=getattr(args, "limit", 5))
    elif args.command in ("scan", "broadcast"):
        cmd_scan(args.format, force=getattr(args, "force", False))
    elif args.command == "watch":
        cmd_watch(once=getattr(args, "once", False))
    elif args.command == "feed":
        cmd_feed(args.limit)
    elif args.command == "optimize-profile":
        cmd_optimize_profile(args.platform, apply=args.apply)
    elif args.command == "repair":
        cmd_repair()
    elif args.command == "review":
        cmd_review()
    elif args.command == "run":
        from src import scheduler
        from src.log_setup import file_handler as _fh
        # The 24/7 agent logs every decision (skips, gate verdicts, retries) at INFO, not just warnings.
        _root = logging.getLogger()
        _root.setLevel(os.getenv("LOG_LEVEL", "INFO"))
        if _fh() not in _root.handlers:
            _root.addHandler(_fh())
        # HTTP client libraries log full request URLs at INFO, and Telegram URLs carry the bot token.
        for _noisy in ("httpx", "httpcore", "urllib3", "hpack", "composio"):
            logging.getLogger(_noisy).setLevel(logging.WARNING)
        if os.getenv("TELEGRAM_BOT_TOKEN", "").strip() and os.getenv("TELEGRAM_ADMIN_IDS", "").strip():
            # Approval buttons and admin commands arrive by polling (no webhook needed).
            import threading
            from src.webhook_server import telegram_polling_worker
            threading.Thread(target=telegram_polling_worker, name="telegram-polling", daemon=True).start()
        try:
            scheduler.run_forever()
        except scheduler.SchedulerAlreadyRunning as exc:
            print(f"Scheduler already running: {exc}", file=sys.stderr)
            return 1
    elif args.command in ("sidecar", "run-continuous"):
        run_scheduled_sidecar(getattr(args, "interval", 1))
    elif args.command == "youtube-auth":
        return cmd_youtube_auth(port=args.port, check=args.check)
    elif args.command == "tiktok-auth":
        cmd_tiktok_auth(
            code=getattr(args, "code", None),
            redirect_uri=getattr(args, "redirect", None),
            generate_url=getattr(args, "generate_url", False),
            refresh=getattr(args, "refresh", False),
        )
    elif args.command == "tiktok-test":
        cmd_tiktok_test(publish=getattr(args, "publish", False))
    elif args.command == "purge-staging":
        cmd_purge_staging(hours=getattr(args, "hours", 48), dry_run=getattr(args, "dry_run", False))
    elif args.command == "studio":
        cmd_studio(args.port)
    elif args.command == "telegram-id":
        cmd_telegram_detect()
    elif args.command == "evaluate":
        return cmd_evaluate(args.weekly, args.notify, args.apply)
    elif args.command == "growth":
        return cmd_growth(args.snapshot)
    elif args.command == "pause":
        return cmd_pause(args.reason)
    elif args.command == "resume":
        return cmd_resume()
    elif args.command == "digest":
        return cmd_digest(args.include_simulated, args.notify)
    elif args.command == "brand-kit":
        return cmd_brand_kit()
    elif args.command == "ig-assets":
        return cmd_ig_assets()
    elif args.command == "dryrun":
        return cmd_dryrun(args.format, args.url)
    elif args.command == "llm-check":
        return cmd_llm_check()
    elif args.command == "telegram-setup":
        return cmd_telegram_setup(delete_webhook=args.delete_webhook, whoami=args.whoami)
    else:
        cmd_status()
        print("Tip: Run 'python manage.py watch' to monitor live broadcasts, or 'python manage.py --help'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())



