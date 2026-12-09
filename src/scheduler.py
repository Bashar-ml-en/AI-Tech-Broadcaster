"""
The single scheduler for AI Tech Broadcaster.

Before this module there were four independent triggers (launchd `--sidecar`,
the uvicorn startup loop, GitHub Actions -> Vercel cron, and manual CLI calls),
none of which knew about the others. Now every long-running entry point
(`manage.py run`, `manage.py sidecar`, `pipeline.py --sidecar`, the web
server's startup hook) calls `run_forever()` here, and an instance lock makes
sure only ONE scheduler runs per machine.

Jobs (all intervals via env):
  radar     SCHEDULE_RADAR_MINUTES (10)   breaking-news fast lane (Lab Radar)
  story     SCHEDULE_STORY_MINUTES (15)
  reel      SCHEDULE_REEL_MINUTES  (30)
  post      SCHEDULE_POST_MINUTES  (60)
  engage    SCHEDULE_ENGAGE_MINUTES (15)  comment ingest + Telegram approval cards
  insights  SCHEDULE_INSIGHTS_HOURS (6)   metrics + repair + cloud sync

Safety rails:
  * Daily caps per format and overall (MAX_*_PER_DAY) so a bug or a busy news
    day can never spam the accounts (TikTok already flagged us once).
  * Cadence state persists in storage/scheduler_state.json, so restarts don't
    re-fire everything at once.
  * Chrono peak-window gating for scheduled formats (ENABLE_CHRONO_SCHEDULER).
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("scheduler")

ROOT_DIR = Path(__file__).resolve().parent.parent
STATE_PATH = ROOT_DIR / "storage" / "scheduler_state.json"
INSTANCE_LOCK_PATH = ROOT_DIR / "storage" / ".scheduler.lock"

FORMATS = ("story", "reel", "post")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)).strip())
    except (TypeError, ValueError):
        return default


def _env_true(name: str, default: str = "true") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def intervals() -> Dict[str, int]:
    """Job intervals in seconds (re-read each tick so env changes apply)."""
    return {
        "radar": max(60, _env_int("SCHEDULE_RADAR_MINUTES", 10) * 60),
        "story": max(60, _env_int("SCHEDULE_STORY_MINUTES", 15) * 60),
        "reel": max(60, _env_int("SCHEDULE_REEL_MINUTES", 30) * 60),
        "post": max(60, _env_int("SCHEDULE_POST_MINUTES", 60) * 60),
        "engage": max(60, _env_int("SCHEDULE_ENGAGE_MINUTES", 15) * 60),
        "insights": max(300, _env_int("SCHEDULE_INSIGHTS_HOURS", 6) * 3600),
        "plan": max(900, _env_int("BRAIN_PLAN_HOURS", 6) * 3600),
        "review": max(3600, _env_int("REVIEW_INTERVAL_DAYS", 7) * 86400),
        "evaluate": max(3600, _env_int("EVALUATE_INTERVAL_HOURS", 24) * 3600),
        "strategy": max(86400, _env_int("STRATEGY_INTERVAL_DAYS", 7) * 86400),
    }


def daily_caps() -> Dict[str, int]:
    return {
        "story": _env_int("MAX_STORIES_PER_DAY", 4),
        "reel": _env_int("MAX_REELS_PER_DAY", 3),
        "post": _env_int("MAX_POSTS_PER_DAY", 3),
        "total": _env_int("MAX_TOTAL_PER_DAY", 8),
    }


# ---------------------------------------------------------------------------
# Chrono peak-window gate (moved here from webhook_server)
# ---------------------------------------------------------------------------

def chrono_gate_allows(format_type: str, now_ts: float, last_ts: Optional[float],
                       interval_minutes: int) -> Tuple[bool, str]:
    min_interval_sec = max(60, int(interval_minutes) * 60)
    if last_ts is not None and (now_ts - last_ts) < min_interval_sec:
        return False, "interval_not_elapsed"
    if not _env_true("ENABLE_CHRONO_SCHEDULER"):
        return True, "chrono_disabled"
    try:
        from src.chrono_optimizer import is_peak_window, next_slot

        raw = os.getenv("ENABLED_PLATFORMS", "facebook,instagram,threads,tiktok")
        platforms = [p.strip().lower() for p in raw.split(",")
                     if p.strip().lower() in ("facebook", "instagram", "threads", "tiktok", "x")] or ["instagram"]
        now_dt = datetime.fromtimestamp(now_ts, tz=timezone.utc)
        if any(is_peak_window(p, format_type=format_type, now=now_dt) for p in platforms):
            return True, "peak_window"
        nxt = next_slot(platforms[0], format_type=format_type, now=now_dt)
        max_defer_sec = max(min_interval_sec * 4, 4 * 3600)
        # Fall back to an off-peak post only when the next peak window is far away: a reel at
        # 16:00 when the 19:00 peak is 3 hours off wastes the post (the fallback used to fire then).
        wait_s = (nxt - now_dt).total_seconds()
        far = wait_s > _env_int("CHRONO_MAX_WAIT_HOURS", 6) * 3600
        if last_ts is not None and (now_ts - last_ts) >= max_defer_sec and far:
            return True, f"max_defer_fallback(next_slot={nxt.isoformat()})"
        return False, f"deferred_until_{nxt.isoformat()}"
    except Exception as exc:  # chrono is an optimisation; never block publishing on it
        logger.debug("Chrono check failed open for %s: %s", format_type, exc)
        return True, "chrono_fallback_open"


# ---------------------------------------------------------------------------
# Persistent state
# ---------------------------------------------------------------------------

NETWORK_PROBE_HOST = "generativelanguage.googleapis.com"


def network_online(timeout: float = 4.0) -> bool:
    """Can we reach the internet right now? A Mac waking for a minute from sleep has no network;
    running jobs then only produces failures (and can trip the auto-pause). SCHEDULER_NETWORK_CHECK=false disables."""
    if not _env_true("SCHEDULER_NETWORK_CHECK"):
        return True
    import socket
    try:
        socket.create_connection((os.getenv("NETWORK_PROBE_HOST", NETWORK_PROBE_HOST), 443), timeout=timeout).close()
        return True
    except OSError:
        return False


def run_golden_set() -> Dict[str, Any]:
    """Replay the frozen past mistakes (tests/golden) against the running code and config.
    Offline and LLM-free. The result is kept for the dashboard (storage/golden_status.json)."""
    import subprocess
    root = Path(__file__).resolve().parent.parent
    try:
        proc = subprocess.run([sys.executable, "-m", "pytest", "tests/golden", "-q", "-p", "no:cacheprovider"],
                              cwd=root, capture_output=True, text=True, timeout=300)
        lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
        out = {"ok": proc.returncode == 0, "summary": (lines[-1] if lines else proc.stderr[-300:]), "at": time.time()}
    except Exception as exc:  # noqa: BLE001
        out = {"ok": False, "summary": f"could not run: {exc}", "at": time.time()}
    try:
        (root / "storage" / "golden_status.json").write_text(json.dumps(out))
    except OSError:
        pass
    return out


def story_brief_earliest_hour_utc() -> int:
    """UTC hour after which the daily story brief may post.

    STORY_BRIEF_EARLIEST_HOUR_UTC wins when set. Otherwise, with AUDIENCE_UTC_OFFSET_HOURS set, it is
    the audience's local STORY_BRIEF_LOCAL_HOUR (default 19:00, the evening peak) in UTC; else 15 UTC.
    """
    if os.getenv("STORY_BRIEF_EARLIEST_HOUR_UTC", "").strip():
        return _env_int("STORY_BRIEF_EARLIEST_HOUR_UTC", 15)
    from src.chrono_optimizer import audience_utc_offset
    offset = audience_utc_offset()
    if offset is None:
        return 15
    return (_env_int("STORY_BRIEF_LOCAL_HOUR", 19) - offset) % 24


class SchedulerState:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path or STATE_PATH)
        self.data: Dict[str, Any] = {"last_run": {}, "daily": {}, "breaking_done": []}
        self.load()

    def load(self) -> None:
        try:
            if self.path.exists():
                loaded = json.loads(self.path.read_text())
                if isinstance(loaded, dict):
                    self.data.update(loaded)
        except (OSError, ValueError) as exc:
            logger.warning("Scheduler state unreadable (%s); starting fresh.", exc)

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2))
            tmp.replace(self.path)
        except OSError as exc:
            logger.warning("Could not persist scheduler state: %s", exc)

    def last(self, job: str) -> Optional[float]:
        v = self.data["last_run"].get(job)
        return float(v) if v is not None else None

    def mark(self, job: str, ts: float) -> None:
        self.data["last_run"][job] = ts

    @staticmethod
    def _day(ts: float) -> str:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")

    def count(self, fmt: str, ts: float) -> int:
        return int(self.data["daily"].get(self._day(ts), {}).get(fmt, 0))

    def bump(self, fmt: str, ts: float) -> None:
        day = self._day(ts)
        # keep only the last 7 days
        self.data["daily"] = {d: v for d, v in self.data["daily"].items() if d >= self._day(ts - 7 * 86400)}
        bucket = self.data["daily"].setdefault(day, {})
        bucket[fmt] = int(bucket.get(fmt, 0)) + 1
        bucket["total"] = int(bucket.get("total", 0)) + 1

    def breaking_seen(self, url: str) -> bool:
        return url in self.data.get("breaking_done", [])

    def remember_breaking(self, url: str) -> None:
        done: List[str] = self.data.setdefault("breaking_done", [])
        done.append(url)
        del done[:-200]


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

def _snapshot_followers() -> Dict[str, Any]:
    try:
        from src import growth
        return growth.snapshot_accounts()
    except Exception as exc:  # noqa: BLE001 - growth tracking must never stop the insights job
        return {"status": "error", "error": str(exc)[:200]}


class Scheduler:
    def __init__(self, state: Optional[SchedulerState] = None):
        self.state = state or SchedulerState()
        self.status: Dict[str, Any] = {"phase": "idle", "last_result": None, "last_tick": None}

    # -- helpers -----------------------------------------------------------
    def _cap_reached(self, fmt: str, now: float) -> Optional[str]:
        caps = daily_caps()
        if self.state.count("total", now) >= caps["total"]:
            return f"daily total cap {caps['total']} reached"
        if fmt in caps and self.state.count(fmt, now) >= caps[fmt]:
            return f"daily {fmt} cap {caps[fmt]} reached"
        return None

    def _run_cycle(self, fmt: str, now: float, candidates: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        from src import pipeline

        self.status["phase"] = f"running:{fmt}"
        try:
            from src import runlog
            ctx = runlog.run_context(f"cycle-{fmt}")
        except Exception:  # runlog optional
            import contextlib
            ctx = contextlib.nullcontext()
        with ctx:
            return self._run_cycle_inner(fmt, now, candidates)

    def _run_cycle_inner(self, fmt: str, now: float, candidates: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        from src import pipeline

        try:
            if candidates is not None:
                res = pipeline.execute_broadcast_cycle(target_format=fmt, candidates_override=candidates)
            else:
                res = pipeline.execute_broadcast_cycle(target_format=fmt)
        finally:
            self.status["phase"] = "idle"
        res = res or {"status": "no_new_stories"}
        from src import ops
        res["outcome"] = ops.cycle_outcome(res)
        if res["outcome"] == "published":  # blocked or failed posts never use up a daily cap
            self.state.bump(fmt, now)
        self._record(fmt, res)
        res["_ops_recorded"] = True
        self.status["last_result"] = {"format": fmt, "status": res.get("status"), "post_id": res.get("post_id")}
        return res

    @staticmethod
    def _record(fmt: str, res: Dict[str, Any]) -> None:
        try:
            from src import ops
            ops.record_cycle(fmt, res)
        except Exception as exc:  # alerting must never break the scheduler
            logger.warning("[Scheduler] ops record failed: %s", exc)

    # -- jobs --------------------------------------------------------------
    def run_radar(self, now: float) -> Dict[str, Any]:
        """Breaking-news fast lane: publish an official lab launch within minutes."""
        if not _env_true("ENABLE_BREAKING_LANE"):
            return {"status": "disabled"}
        from src import pipeline, source_engine

        hours = float(os.getenv("SOURCE_BREAKING_HOURS", "6"))
        harvest = source_engine.harvest(max_age_hours=hours)
        fresh = [s for s in harvest.breaking
                 if not self.state.breaking_seen(s["url"]) and not pipeline.is_already_covered(s["url"], s["headline"])]
        if not fresh:
            return {"status": "no_breaking", "checked": len(harvest.signals)}

        fmt = os.getenv("BREAKING_FORMAT", "reel").strip().lower()
        fmt = fmt if fmt in FORMATS else "reel"
        cap = self._cap_reached(fmt, now)
        if cap:
            return {"status": "capped", "reason": cap, "pending": [s["headline"] for s in fresh[:3]]}
        last_breaking = self.state.last("breaking_publish")
        min_gap = _env_int("BREAKING_MIN_GAP_MINUTES", 45) * 60
        if last_breaking is not None and now - last_breaking < min_gap:
            return {"status": "gap_wait", "pending": [s["headline"] for s in fresh[:3]]}

        top = fresh[0]
        logger.info("[Scheduler] BREAKING fast lane -> %s: %s (score %.1f)", fmt, top["headline"], top["score"])
        res = self._run_cycle(fmt, now, candidates=[top])
        outcome = res.get("outcome")
        attempts = self.state.data.setdefault("breaking_attempts", {})
        attempts[top["url"]] = int(attempts.get(top["url"], 0)) + 1
        # Only a publish or a final gate block retires the story; a render/network failure may retry once.
        if outcome in ("published", "blocked") or attempts[top["url"]] >= 2:
            self.state.remember_breaking(top["url"])
            attempts.pop(top["url"], None)
        if len(attempts) > 50:
            self.state.data["breaking_attempts"] = dict(list(attempts.items())[-50:])
        if outcome == "published":
            self.state.mark("breaking_publish", now)
            # A breaking publish also satisfies that format's next regular slot.
            self.state.mark(fmt, now)
        return {"status": "published" if outcome == "published" else res.get("status"),
                "outcome": outcome, "story": top["headline"], "result": res, "_ops_recorded": True}

    def run_format(self, fmt: str, now: float) -> Dict[str, Any]:
        cap = self._cap_reached(fmt, now)
        if cap:
            return {"status": "capped", "reason": cap}
        if fmt == "story" and os.getenv("STORY_MODE", "daily_brief").strip().lower() == "daily_brief":
            return self.run_story_brief(now)
        if _env_true("ENABLE_BRAIN"):
            from src import brain

            slot = brain.next_slot_for(fmt, now)
            if slot:
                logger.info("[Scheduler] %s from brain plan: %s (angle: %s)",
                            fmt, slot["story"]["headline"], slot.get("angle") or "-")
                res = self._run_cycle(fmt, now, candidates=[brain.candidate_from_slot(slot)])
                brain.complete_slot(slot["index"], res)
                return {**res, "planned": True}
            plan = brain.load_plan(now)
            # Only a plan built from a successful news fetch may veto a format. Plans from before
            # this check (no "radar_ok") could have been built offline: they never veto.
            if plan is not None and (plan.get("radar_ok") or int(plan.get("radar_size") or 0) > 0):
                # The editor has a current plan with nothing for this format: publishing less
                # beats filling the slot with weak stories. (Breaking news still uses the radar lane.)
                return {"status": "editor_skipped", "reason": f"no {fmt} worth publishing in the current plan"}
        return self._run_cycle(fmt, now)

    def run_story_brief(self, now: float) -> Dict[str, Any]:
        """One 5-8 frame Story brief per day, posted once enough of today's news is out."""
        day = SchedulerState._day(now)
        if self.state.data.get("story_brief_day") == day:
            return {"status": "done_today"}
        earliest = story_brief_earliest_hour_utc()
        if datetime.fromtimestamp(now, tz=timezone.utc).hour < earliest:
            return {"status": "waiting", "reason": f"brief posts after {earliest}:00 UTC"}
        from src import story_brief

        # A blocked brief is retried only when its content changed (a new reel was published),
        # at most STORY_BRIEF_MAX_ATTEMPTS a day: re-rendering the same recap every 15 minutes
        # produced the same block and a new Telegram alert each time (2026-12-08).
        tries = self.state.data.setdefault("story_brief_tries", {})
        today = tries.get(day) or {"n": 0, "sig": None}
        sig = ",".join(str(i["post_id"]) for i in story_brief.todays_items(now))
        if today["n"] >= _env_int("STORY_BRIEF_MAX_ATTEMPTS", 2):
            return {"status": "gave_up_today", "reason": f"{today['n']} blocked attempts today"}
        if today["n"] and today.get("sig") == sig:
            return {"status": "waiting", "reason": "brief was blocked; retrying once a new reel is published"}
        res = story_brief.run_daily_brief(now)
        from src import ops
        outcome = ops.cycle_outcome(res)
        if outcome == "published":
            self.state.data["story_brief_day"] = day
            self.state.bump("story", now)
        elif outcome in ("blocked", "failed"):
            tries[day] = {"n": today["n"] + 1, "sig": sig}
            for old_day in [d for d in tries if d != day]:
                tries.pop(old_day, None)
        return res

    @staticmethod
    def run_plan(now: float) -> Dict[str, Any]:
        if not _env_true("ENABLE_BRAIN"):
            return {"status": "disabled"}
        from src import brain

        plan = brain.make_plan(now)
        return {"status": plan["mode"], "slots": len(plan["slots"]), "rejected": len(plan["rejected"])}

    @staticmethod
    def run_review() -> Dict[str, Any]:
        from src import kpi

        return kpi.weekly_review(send_telegram=_env_true("REVIEW_SEND_TELEGRAM"))

    @staticmethod
    def run_evaluate() -> Dict[str, Any]:
        from src import trace_store
        from src.evaluators import run_daily
        trace_store.prune()
        card = run_daily(notify=_env_true("EVALUATOR_SEND_TELEGRAM"))
        try:
            from src.evaluators import weak_points
            weak_points.alert_if_needed(weak_points.evaluate())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Scheduler] weak-point check failed: %s", exc)
        golden = run_golden_set()
        if not golden.get("ok"):
            from src import ops
            ops.alert(f"Reach golden set FAILED: a past mistake is no longer caught.\n{golden.get('summary', '')}",
                      key="golden_failed", min_gap_s=12 * 3600)
        return {"performance": (card.get("performance") or {}).get("grade"),
                "health": (card.get("health") or {}).get("grade"), "report": card.get("report")}

    @staticmethod
    def run_strategy() -> Dict[str, Any]:
        from src.evaluators import run_weekly
        card = run_weekly(notify=_env_true("EVALUATOR_SEND_TELEGRAM"), apply=_env_true("STRATEGIST_APPLY"))
        return {"decision": card.get("decision"), "report": card.get("report")}

    @staticmethod
    def run_engage() -> Dict[str, Any]:
        from src import community_engine, telegram_reply_gate

        ingest = community_engine.ingest_and_queue_comments(allow_simulated=False)
        cards = telegram_reply_gate.send_pending_reply_cards()
        return {"ingest": ingest, "cards_count": len(cards or [])}

    @staticmethod
    def run_insights() -> Dict[str, Any]:
        from src import insights_collector, r2_storage, repair_engine

        out = {
            "insights": insights_collector.collect_recent_insights(),
            "followers": _snapshot_followers(),
            "repair": repair_engine.run_repair_cycle(),
        }
        try:  # fresh metrics are in: explain every reel that just turned 24 h / 72 h old
            from src.evaluators import reel_postmortem
            out["postmortem"] = reel_postmortem.run()
        except Exception as exc:  # noqa: BLE001 - analysis never blocks the insights job
            out["postmortem"] = {"status": "error", "error": str(exc)[:200]}
        out["cloud_sync"] = r2_storage.sync_state_to_cloud()
        return out

    def _log_format_status(self, outcome: Dict[str, Any], now: float) -> None:
        """Say why a format did or did not post (once per change, not every tick), and keep the latest
        status per format in the state so the dashboard can show it."""
        seen = self.state.data.setdefault("format_status", {})
        for job in FORMATS + ("plan", "offline"):
            res = outcome.get(job)
            if not isinstance(res, dict):
                continue
            status = str(res.get("outcome") or res.get("status") or "?")
            reason = str(res.get("reason") or res.get("error") or "")[:160]
            key = f"{status}|{reason}"
            if (seen.get(job) or {}).get("key") != key:
                logger.info("[Scheduler] %s: %s%s", job, status, f" ({reason})" if reason else "")
            seen[job] = {"key": key, "status": status, "reason": reason, "at": now}

    # -- tick --------------------------------------------------------------
    def tick(self, now: Optional[float] = None) -> Dict[str, Any]:
        now = now if now is not None else time.time()
        iv = intervals()
        outcome: Dict[str, Any] = {}

        # Another machine runs Reach (e.g. the server while this Mac is open): do nothing at all.
        try:
            from src import host_lease
            may_run, holder = host_lease.check(now)
        except Exception as exc:  # noqa: BLE001 - a lease bug must not stop a lone engine
            logger.warning("[Scheduler] host lease check failed: %s", exc)
            may_run, holder = True, None
        if not may_run:
            self.status["last_tick"] = now
            return {"standby": {"status": "standby", "holder": (holder or {}).get("host")}}

        def due(job: str) -> bool:
            last = self.state.last(job)
            return last is None or now - last >= iv[job]

        def guarded(job: str, fn) -> None:
            try:
                outcome[job] = fn()
            except Exception as exc:  # isolate every job
                logger.exception("[Scheduler] %s job failed: %s", job, exc)
                outcome[job] = {"status": "error", "error": str(exc)}
            finally:
                self.state.mark(job, now)
                self.state.save()
            res = outcome.get(job)
            if job in FORMATS + ("radar",) and isinstance(res, dict) and not res.get("_ops_recorded"):
                self._record(job, res)

        try:
            from src import ops
            pause_info = ops.paused()
        except Exception:  # noqa: BLE001 - a broken pause file must not stop data jobs
            pause_info = None

        online = network_online()
        if not online:
            # No network (usually the Mac waking briefly from sleep): skip every network job WITHOUT
            # marking it as run, so it fires as soon as the network is back.
            if not self.status.get("offline_since"):
                self.status["offline_since"] = now
                logger.warning("[Scheduler] no network: skipping planning, publishing and community jobs until it returns.")
            outcome["offline"] = {"status": "offline", "since": self.status["offline_since"]}
        elif self.status.pop("offline_since", None):
            logger.info("[Scheduler] network is back; resuming jobs.")
            (self.state.data.get("format_status") or {}).pop("offline", None)

        if not online:
            pass
        elif pause_info:
            # Paused (manually or after repeated failures): no planning, rendering or publishing.
            outcome["paused"] = {"status": "paused", "reason": pause_info.get("reason")}
        else:
            # 0. Editor-in-chief plans the next hours before anything is published.
            if due("plan"):
                guarded("plan", lambda: self.run_plan(now))
                if (outcome.get("plan") or {}).get("status") == "offline":
                    # Sources unreachable: try again in 10 minutes instead of in 6 hours.
                    self.state.mark("plan", now - iv["plan"] + 600)
                    self.state.save()

            # 1. Breaking-news fast lane first: speed matters most.
            if due("radar"):
                guarded("radar", lambda: self.run_radar(now))

            # 2. Regular formats with chrono peak gating.
            for fmt in FORMATS:
                allowed, reason = chrono_gate_allows(fmt, now, self.state.last(fmt), iv[fmt] // 60)
                if allowed:
                    guarded(fmt, lambda f=fmt: self.run_format(f, now))
                elif reason.startswith("deferred_until_"):
                    outcome[fmt] = {"status": "deferred", "reason": reason}

        self._log_format_status(outcome, now)

        # 3. Community + insights (they need the network too).
        if not online:
            pass
        elif due("engage"):
            guarded("engage", self.run_engage)
        if online and due("insights"):
            guarded("insights", self.run_insights)
        if due("review"):
            guarded("review", self.run_review)
        if due("evaluate"):
            guarded("evaluate", self.run_evaluate)
        if due("strategy"):
            guarded("strategy", self.run_strategy)

        try:
            from src import ops
            if ops.heartbeat_due(now):
                outcome["heartbeat"] = ops.heartbeat(self.state.data["daily"].get(SchedulerState._day(now), {}), now)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Scheduler] heartbeat failed: %s", exc)

        try:
            from src import live_status
            live_status.publish(self.state.data, now)
        except Exception as exc:  # noqa: BLE001 - the dashboard feed must never stop the agent
            logger.warning("[Scheduler] live status failed: %s", exc)

        self.status["last_tick"] = now
        return outcome

    def stagger_first_run(self, now: Optional[float] = None) -> None:
        """On a brand-new state file, spread the first runs out instead of firing everything at boot."""
        now = now if now is not None else time.time()
        iv = intervals()
        offsets = {"plan": 20, "radar": 30, "story": 60, "reel": 180, "post": 300, "engage": 120,
                   "insights": 600, "review": 3600, "evaluate": 7200, "strategy": 86400}
        changed = False
        for job, off in offsets.items():
            if self.state.last(job) is None:
                self.state.mark(job, now - iv[job] + off)
                changed = True
        if changed:
            self.state.save()


# ---------------------------------------------------------------------------
# Process entry points
# ---------------------------------------------------------------------------

class SchedulerAlreadyRunning(RuntimeError):
    pass


_instance_lock_file = None
_bg_thread: Optional[threading.Thread] = None
_stop = threading.Event()
SCHEDULER: Optional[Scheduler] = None


def acquire_instance_lock(path: Path = INSTANCE_LOCK_PATH):
    """Exclusive, non-blocking lock held for the process lifetime. One scheduler per machine."""
    global _instance_lock_file
    if _instance_lock_file is not None and not _instance_lock_file.closed:
        return _instance_lock_file  # this process already owns the scheduler lock
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, OSError) as exc:
        fh.close()
        raise SchedulerAlreadyRunning(f"another scheduler holds {path}") from exc
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    _instance_lock_file = fh
    return fh


def run_forever(tick_seconds: float = 10.0) -> None:
    """Blocking scheduler loop for CLI / launchd. Exits if another scheduler is running."""
    global SCHEDULER
    acquire_instance_lock()
    if threading.current_thread() is threading.main_thread():
        # launchd/systemd stop with SIGTERM: finish the tick and release the host lease cleanly.
        import signal
        signal.signal(signal.SIGTERM, lambda *_: _stop.set())
    SCHEDULER = Scheduler()
    SCHEDULER.stagger_first_run()
    logger.info("[Scheduler] started (pid %s). Intervals: %s Caps: %s", os.getpid(), intervals(), daily_caps())
    try:
        while not _stop.is_set():
            SCHEDULER.tick()
            _stop.wait(tick_seconds)
    finally:
        from src import host_lease
        host_lease.release()


def start_background(tick_seconds: float = 10.0) -> bool:
    """Start the scheduler in a daemon thread (web server mode). Returns False if one already runs."""
    global _bg_thread
    if _bg_thread and _bg_thread.is_alive():
        return True
    try:
        acquire_instance_lock()
    except SchedulerAlreadyRunning as exc:
        logger.warning("[Scheduler] not started in this process: %s", exc)
        return False

    def _loop():
        global SCHEDULER
        SCHEDULER = Scheduler()
        SCHEDULER.stagger_first_run()
        logger.info("[Scheduler] background thread started (pid %s).", os.getpid())
        while not _stop.is_set():
            SCHEDULER.tick()
            _stop.wait(tick_seconds)

    _stop.clear()
    _bg_thread = threading.Thread(target=_loop, name="broadcaster-scheduler", daemon=True)
    _bg_thread.start()
    return True


def stop() -> None:
    _stop.set()


def is_running() -> bool:
    return bool(_bg_thread and _bg_thread.is_alive()) or SCHEDULER is not None
