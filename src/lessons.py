"""
Lessons engine: the agent learns from its own mistakes, with you in the loop and a way back.

1. A post is blocked by the quality gate (fact-check, attribution, numbers...). One small LLM call
   (eval budget, never the posting budget) turns the failure into a one-sentence rule for the
   scriptwriter, e.g. "Only credit the lab named on the source page".
2. Near-duplicates of an existing lesson are not added again; the existing one is reinforced.
3. New lessons wait as "proposed" until you approve them in Telegram (/lessons, /approve N,
   /reject N). Set LESSONS_AUTO_APPROVE=true to skip that step.
4. Active lessons go into the scriptwriter prompt next to the engagement rules.
5. Each use is scored: the post passed the gate -> helpful, blocked by the same check -> harmful.
   After 5 uses a lesson that hurts more than it helps retires itself.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from typing import Any, Dict, List, Optional

from src import trace_store

logger = logging.getLogger("lessons")

MAX_ACTIVE_IN_PROMPT = 5
MIN_USES_TO_JUDGE = 5
SIMILAR = 0.6

SCHEMA = """
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    text TEXT NOT NULL,
    source TEXT,             -- gate:<check> | human | engagement
    evidence TEXT,           -- the failure it came from
    status TEXT NOT NULL,    -- proposed | active | rejected | retired
    seen INTEGER DEFAULT 1,  -- how many failures produced this same lesson
    uses INTEGER DEFAULT 0,
    helpful INTEGER DEFAULT 0,
    harmful INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS lesson_uses (
    post_id INTEGER,
    lesson_id INTEGER,
    at REAL,
    scored INTEGER DEFAULT 0
);
"""

# Gate checks whose failures say something about the writing (not about broken media or a dupe).
LEARNABLE_CHECKS = {"reality_judge", "numeric_grounding", "attribution", "super_quality_judge", "banned_content"}


def _conn() -> sqlite3.Connection:
    conn = trace_store._connect()
    conn.executescript(SCHEMA)
    return conn


def _similar(a: str, b: str) -> float:
    from src.semantic_memory import tokenize
    ta, tb = set(tokenize(a)), set(tokenize(b))
    return len(ta & tb) / max(1, len(ta | tb))


def _draft_lesson(check: str, detail: str, headline: str) -> Optional[str]:
    from src import llm_client
    prompt = f"""A post by an AI-news Instagram account was BLOCKED before publishing.
Check that failed: {check}
Why: {detail[:600]}
Post headline: {headline[:160]}

Write ONE short, general instruction (max 25 words) for the scriptwriter that would have prevented
this kind of failure on ANY future story. No story-specific names or numbers. Imperative voice.
Return JSON: {{"lesson": "<instruction>"}}"""
    try:
        data = llm_client.generate_json(prompt, purpose="eval:lesson", temperature=0.2, max_attempts=1,
                                        required_keys=("lesson",))
    except Exception as exc:  # noqa: BLE001 - learning is best-effort
        logger.info("[Lessons] no lesson drafted: %s", exc)
        return None
    text = " ".join(str(data.get("lesson") or "").split())
    return text[:220] if len(text.split()) >= 4 else None


def learn_from_block(post_id: Optional[int], checks: List[Dict[str, Any]], headline: str = "",
                     drafter=None) -> List[int]:
    """Turn the learnable failures of one blocked post into lessons. Returns the lesson ids touched."""
    touched: List[int] = []
    drafter = drafter or _draft_lesson
    for c in checks or []:
        name = str(c.get("name") or "")
        if c.get("passed") or name not in LEARNABLE_CHECKS:
            continue
        text = drafter(name, str(c.get("detail") or ""), headline)
        if not text:
            continue
        try:
            with _conn() as conn:
                rows = conn.execute("SELECT id, text FROM lessons WHERE status IN ('proposed','active')").fetchall()
                dup = next((lid for lid, t in rows if _similar(t, text) >= SIMILAR), None)
                if dup:
                    conn.execute("UPDATE lessons SET seen = seen + 1 WHERE id = ?", (dup,))
                    touched.append(dup)
                    continue
                status = "active" if os.getenv("LESSONS_AUTO_APPROVE", "").strip().lower() in ("1", "true", "yes") \
                    else "proposed"
                cur = conn.execute(
                    "INSERT INTO lessons (created_at, text, source, evidence, status) VALUES (?,?,?,?,?)",
                    (time.time(), text, f"gate:{name}", f"post {post_id}: {str(c.get('detail') or '')[:300]}", status))
                touched.append(cur.lastrowid)
                if status == "proposed":
                    _notify_proposed(cur.lastrowid, text, name)
        except sqlite3.Error as exc:
            logger.warning("[Lessons] could not save lesson: %s", exc)
    return touched


def propose(text: str, source: str, evidence: str = "", notify: bool = True) -> Optional[int]:
    """Add a lesson from any evaluator (e.g. the reel post-mortem). A near-duplicate of a lesson
    that is proposed or active is reinforced instead. Returns the lesson id, or None on error."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        with _conn() as conn:
            rows = conn.execute("SELECT id, text FROM lessons WHERE status IN ('proposed','active')").fetchall()
            dup = next((lid for lid, t in rows if _similar(t, text) >= SIMILAR), None)
            if dup:
                conn.execute("UPDATE lessons SET seen = seen + 1 WHERE id = ?", (dup,))
                return dup
            status = "active" if os.getenv("LESSONS_AUTO_APPROVE", "").strip().lower() in ("1", "true", "yes") \
                else "proposed"
            cur = conn.execute(
                "INSERT INTO lessons (created_at, text, source, evidence, status) VALUES (?,?,?,?,?)",
                (time.time(), text, source, evidence[:300], status))
            lid = cur.lastrowid
    except sqlite3.Error as exc:
        logger.warning("[Lessons] could not save lesson: %s", exc)
        return None
    if notify and status == "proposed":
        _notify_proposed(lid, text, source)
    return lid


def _notify_proposed(lesson_id: int, text: str, check: str) -> None:
    try:
        from src import ops
        ops.alert(f"New lesson #{lesson_id} (from a {check} block):\n{text}\n\n"
                  f"Reply /approve {lesson_id} or /reject {lesson_id}", key=f"lesson:{lesson_id}", min_gap_s=0)
    except Exception as exc:  # noqa: BLE001
        logger.info("[Lessons] approval message not sent: %s", exc)


def set_status(lesson_id: int, status: str) -> bool:
    if status not in ("active", "rejected", "retired"):
        return False
    with _conn() as conn:
        return conn.execute("UPDATE lessons SET status = ? WHERE id = ?", (status, int(lesson_id))).rowcount > 0


def listing(statuses=("proposed", "active")) -> List[Dict[str, Any]]:
    with _conn() as conn:
        q = "SELECT id, text, status, seen, uses, helpful, harmful FROM lessons WHERE status IN (%s) ORDER BY id" \
            % ",".join("?" * len(statuses))
        return [dict(zip(("id", "text", "status", "seen", "uses", "helpful", "harmful"), r))
                for r in conn.execute(q, tuple(statuses))]


def active_for_prompt() -> List[Dict[str, Any]]:
    """The lessons to give the scriptwriter: most-reinforced and most-helpful first."""
    try:
        rows = listing(("active",))
    except sqlite3.Error:
        return []
    rows.sort(key=lambda r: (-(r["helpful"] - r["harmful"]), -r["seen"], r["id"]))
    return rows[:MAX_ACTIVE_IN_PROMPT]


_PENDING: Dict[str, List[int]] = {}


def _run_key() -> str:
    try:
        from src import runlog
        return runlog.current_run_id() or "-"
    except Exception:  # noqa: BLE001
        return "-"


def prompt_block() -> str:
    """Scriptwriter prompt text for the active lessons; remembers which were used in this run."""
    rows = active_for_prompt()
    if len(_PENDING) > 200:
        _PENDING.clear()
    _PENDING[_run_key()] = [r["id"] for r in rows]
    if not rows:
        return ""
    return ("\n\nLESSONS FROM OUR OWN PAST MISTAKES (follow them):\n"
            + "\n".join(f"- {r['text']}" for r in rows) + "\n")


def take_pending() -> List[int]:
    return _PENDING.pop(_run_key(), [])


def record_use(post_id: Optional[int], lesson_ids: List[int]) -> None:
    if not post_id or not lesson_ids:
        return
    try:
        with _conn() as conn:
            conn.executemany("INSERT INTO lesson_uses (post_id, lesson_id, at) VALUES (?,?,?)",
                             [(int(post_id), int(i), time.time()) for i in lesson_ids])
            conn.execute("UPDATE lessons SET uses = uses + 1 WHERE id IN (%s)" % ",".join("?" * len(lesson_ids)),
                         tuple(int(i) for i in lesson_ids))
    except sqlite3.Error as exc:
        logger.debug("[Lessons] use not recorded: %s", exc)


def score_post(post_id: Optional[int], checks: List[Dict[str, Any]]) -> None:
    """After the gate: credit or blame the lessons that were in this post's prompt, then retire losers."""
    if not post_id:
        return
    failed = {str(c.get("name")) for c in checks or [] if not c.get("passed")} & LEARNABLE_CHECKS
    try:
        with _conn() as conn:
            uses = conn.execute(
                "SELECT u.rowid, l.id, l.source FROM lesson_uses u JOIN lessons l ON l.id = u.lesson_id"
                " WHERE u.post_id = ? AND u.scored = 0", (int(post_id),)).fetchall()
            for rowid, lid, source in uses:
                own_check = (source or "").split(":", 1)[-1]
                col = "harmful" if own_check in failed else "helpful"
                conn.execute(f"UPDATE lessons SET {col} = {col} + 1 WHERE id = ?", (lid,))
                conn.execute("UPDATE lesson_uses SET scored = 1 WHERE rowid = ?", (rowid,))
            conn.execute("UPDATE lessons SET status = 'retired' WHERE status = 'active' AND uses >= ?"
                         " AND harmful > helpful", (MIN_USES_TO_JUDGE,))
    except sqlite3.Error as exc:
        logger.debug("[Lessons] scoring failed: %s", exc)


def telegram_command(text: str) -> Optional[str]:
    """/lessons, /approve N, /reject N, /retire N -> reply text; None if not a lessons command."""
    parts = (text or "").strip().split()
    if not parts:
        return None
    cmd = parts[0].lower().split("@")[0]
    if cmd == "/lessons":
        rows = listing()
        if not rows:
            return "No lessons yet. They appear when the quality gate blocks a post."
        return "Lessons:\n" + "\n".join(
            f"#{r['id']} [{r['status']}] {r['text']} (seen {r['seen']}, used {r['uses']}, "
            f"+{r['helpful']}/-{r['harmful']})" for r in rows)
    actions = {"/approve": "active", "/reject": "rejected", "/retire": "retired"}
    if cmd in actions:
        if len(parts) < 2 or not parts[1].lstrip("#").isdigit():
            return f"Usage: {cmd} <lesson number>"
        lid = int(parts[1].lstrip("#"))
        return (f"Lesson #{lid} is now {actions[cmd]}." if set_status(lid, actions[cmd])
                else f"No lesson #{lid}.")
    return None
