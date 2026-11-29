# AI Tech Broadcaster: System Audit

**Date:** 2026-11-29. **Scope:** all of `src/` (about 35k lines of Python), the schedulers, the config, and the live database (`storage/published_history.db`).

**Tests:** 209 passed, 2 skipped and 1 failed. The failure is `test_style_rotator::test_story_slides_zero_fake_percentages_safe_zones_and_all_styles`: the "ERA OF AI" text is drawn at y=16, outside the story safe zone.

---

## 1. Verdict

The architecture is ambitious, but the product doesn't really exist yet. Every stage of a pipeline is built (harvest, dedup, script, render, gate, publish, learn). In practice it runs almost entirely on fallbacks: no LLM key, no Meta, Threads or X tokens, no B-roll key, and an unaudited TikTok app. The result is template content that reaches one real channel (Telegram).

| Area | Score /10 | One line |
|---|---|---|
| Pipeline skeleton & dedup | 7 | Linear, readable, fail-soft; strong 3-way dedup |
| "Central agent" intelligence | 2 | No real agent; single-shot prompts; swarm layer is dead/broken |
| Content quality (script/hook) | 2 | 357/657 hooks are fallback templates |
| Visual quality | 2 | PIL HUD + cut-out CEO face + procedural "B-roll", ~350 kb/s |
| Truthfulness | 1 | Hard-coded fake benchmarks drawn on every reel/carousel |
| Distribution | 2 | Only Telegram is live; TikTok = inbox drafts; Meta/Threads/X simulated |
| Feedback / learning loop | 1 | `post_metrics` table doesn't exist; 0 views recorded across 657 posts |
| Community management | 5 (design) / 0 (live) | Good human-approved Telegram design; 0 inbox rows |
| Security | 2 | Unauthenticated control API on 0.0.0.0 + Vercel |
| Legal / platform-policy risk | **critical** | Real-CEO likeness + cloned voices, first-person scripts |

### Hard numbers from the DB
- 657 posts between 2026-10-06 and 2026-11-15. No posts at all since 15 Nov, and no daemon is running now.
- Publish status: 433 `simulated`, 154 `partial`, 55 `blocked`, 7 `rendered`, 5 `failed`, **3 `published`**.
- Telegram had 548 real publishes. On TikTok, 309 posts failed (unaudited app or spam risk), and the 153 counted as "published" are really inbox drafts. Facebook, Instagram and Threads were all simulated, 585 each.
- **Total views and total likes are both 0.**
- 443 of 657 hooks are "<CEO> here at <Company>…". Example: "Hello everyone, Jensen Huang here at NVIDIA. The unfolding Jensen Huang scandal…"

---

## 2. Strengths (keep and build on)
1. **Deduplication:** normalized URL, ≥0.5 token Jaccard and TF cosine (`src/pipeline.py:130-209`), plus a UNIQUE `source_url` and a `content_hash`.
2. **Quality-gate design** (`src/quality_gate.py`): source allowlist, number grounding, banned phrases, caption limits and two judges. The skeleton is right, but the judges don't really run yet.
3. **Shared publish result contract** (`src/publish_types.py`) and per-platform idempotency checks by `post_id` (`src/publisher_autonomous.py:276-310`).
4. **Error isolation per platform:** a ThreadPool worker per platform, so one failure doesn't kill the rest.
5. **Simulate / auto / live modes** across publishers.
6. **TikTok token lifecycle**, and Threads quota checks with container polling.
7. **Human-in-the-loop community replies** through Telegram: Send / Edit / Discard, with the diff learned from each edit. This is the right design for brand safety.
8. **Style bandit** (`src/style_rotator.py`) and **chrono slot optimizer** (`src/chrono_optimizer.py`). Both are sound designs that just have no data yet.
9. **Insights collector** refuses to record simulated IDs, so the learning data isn't fake.
10. **About 210 tests**, all fast and mocked.

---

## 3. Weaknesses, ranked

### P0: stop-ship (fix before any account goes live)

**W1. Impersonating real CEOs (legal and ban risk).**
- The repo holds `storage/assets/personas/*.png` and `voices/*_ref.wav` for Altman, Musk, Huang, Pichai, Nadella, Zuckerberg, Amodei, Hassabis and Liang.
- `src/pipeline.py:745-772` makes the LLM write in the first person *as* the CEO.
- `src/video_synthesizer.py:815+` and `:1084-1147` animate a real portrait with a "LIVE" badge.
- `src/voice_cloner.py:201` clones the voice through ElevenLabs or F5-TTS.
- This breaks the Meta, TikTok, YouTube and X rules on impersonation and synthetic media, and ElevenLabs' ToS. It is also a right-of-publicity problem.
- `is_aigc` is set only on the TikTok direct-post path.
- **One strike here can end the brand.**

**W2. Fabricated numbers on screen.**
- `src/video_synthesizer.py:941-943` draws "62% Lower Inference Latency" and "2M Context" on every reel. `:943-974` adds "+14.8% SOTA" and "2.4x Speed".
- `src/carousel_generator.py:465-468` draws "18ms latency, 10x smaller VRAM" on every deck. Poll options and fill bars are hard-coded (`:628`, `:909`).
- The number-grounding gate checks text only, so none of this is caught.
- For an AI-news brand, credibility is the product.

**W3. Unauthenticated control plane.**
- The FastAPI app is bound to `0.0.0.0` and also deployed to Vercel, with no auth on any endpoint:
  - `/api/platforms/configure` overwrites platform tokens in `config/.env` (`src/webhook_server.py:1780`).
  - `/api/mcp/execute` (`:1921`), `/api/broadcast/trigger`, `/api/scan`, `/api/lock/clear` and `PUT /api/posts/{id}`.
- The Telegram webhook doesn't verify the secret-token header or the chat ID (`:1384-1406`, `:652-726`). Reply callbacks have no actor check (`src/telegram_reply_gate.py:308-360`), so anyone can forge "send reply" under your brand.
- The HMAC secret falls back to a hard-coded literal (`src/webhook_server.py:88`).

### P1: why nothing grows

**W4. No real "central agent".**
- All decisions live in one procedural function, `execute_broadcast_cycle` (`src/pipeline.py:1411`).
- `src/agents/swarm_coordinator.py` is never instantiated, and it is broken:
  - It imports `src.dispatcher`, which doesn't exist.
  - It calls `evaluate()` with the wrong signature.
- There is no tool use, planning, reflection or goal tracking.
- "Semantic memory" is term-frequency cosine, not embeddings.

**W5. Four competing schedulers, none of them in charge:**
- launchd running `pipeline.py --sidecar`, hourly with format "all".
- A uvicorn-startup sidecar on 15, 30 and 60 minute cadences, with chrono gating.
- GitHub Actions hitting Vercel every 15 minutes, with a separate `/tmp` database synced last-writer-wins through R2.
- Manual triggers through the CLI and Telegram `/now`.

The `fcntl` lock works only on one host, and `/api/lock/clear` unlinks the lock while it is held. Chrono timing applies to only one of the four schedulers.

**W6. The LLM is effectively off, and it fails open.**
- `GEMINI_API_KEY` is empty, so curation falls back to a scorer whose *minimum* (25/40) equals the threshold: everything qualifies (`src/pipeline.py:578-597`).
- Scripting falls back to an unauthenticated Pollinations endpoint, then to templates.
- The judges start from fixed scores. Any 5–22 word hook scores 9/10 (`src/quality_gate.py:425-561`).
- `qualify_candidate_story` (`:454`) is never called.
- Model IDs are inconsistent: `gemini-3.8-flash` versus a stray `gemini-2.5-flash`, and the README says 2.0.

**W7. The format-specific prompt is dead code.**
- `src/pipeline.py:655-743` builds the format prompt and the learned rules, but only the CEO persona prompt is sent.
- Learned rules are truncated with `[:4]`, so every rule from LR-005 on never reaches the model.
- The "no company greeting" rule contradicts the forced CEO greeting.

**W8. The feedback loop is broken end to end.**
- The `post_metrics` table doesn't exist, and engagement is 0 everywhere.
- TikTok "IDs" are inbox publish_ids, not video IDs, so their metrics can't be fetched.
- Topic and format choice never read analytics.
- `repair_engine` appends canned rules with hard-coded "confidence" and never expires them.
- There is no A/B or experiment framework.

**W9. Distribution is mostly fiction.**
- Meta, Threads and X have no tokens.
- R2 isn't configured, and the "bridge" fallback returns URLs it never uploaded (`src/r2_storage.py:108-115`).
- TikTok inbox drafts are counted as `published` (`src/publisher_tiktok.py:926,989,1068`), and the permalinks point to videos that don't exist.
- Nothing backs off after `spam_risk_too_many_pending_share`; it pushed up to 85 a day.
- **YouTube Shorts and LinkedIn, the two most valuable channels for AI content, are missing.**

**W10. Content is uncompetitive even when it works.**
- Reels are a PIL HUD with a cut-out face over Edge-TTS and stock loops.
- B-roll is procedural ffmpeg noise, because there is no Pexels key and `broll/` is empty.
- There are no screen recordings of the actual product or demo, and no real charts.
- Captions are one template for every platform, with markdown `**` that shows up as literal asterisks. `#Reels #Shorts` appears on TikTok.
- The CTA is always the Telegram channel.
- Scraped bylines ("SARAH PEREZ 8:00 AM PST") leak into subtitles.

**W11. Sourcing is broad but slow and low-signal.**
- There is no recency filter and no velocity or engagement signal.
- The Hugging Face feed is sorted by `lastModified`, so old repos come back as "new release".
- `blog.google` is missing from the allowlist and gets blocked.
- Missing sources:
  - Lab X accounts, API changelogs and deprecation pages.
  - HF trending, r/LocalLLaMA, GitHub trending, Product Hunt.
  - LMArena and Artificial Analysis.
  - xAI, NVIDIA and Apple feeds.
- Breaking news takes 1–2 hours to publish at best.

### P2: engineering health
- **W12. God files:**
  - `src/webhook_server.py` is 3,143 lines: API, schedulers, Telegram bot and about 1,100 lines of inline HTML.
  - `src/pipeline.py` is 1,910 lines, with four near-duplicate format branches.
  - There is a circular import between them.
- **W13. Two parallel publish paths:** `publisher_autonomous` and `publishing_subagent`. There is also no shared LLM client: raw Gemini HTTP calls are spread across 13 modules with no retry or backoff.
- **W14. Silent failures:** bare `except: pass` and `logger.debug` on real errors, no run IDs and no metrics. Tests write into the production log (`storage/logs/broadcaster.log`).
- **W15. Repo hygiene:**
  - About 2,800 lines changed but uncommitted, plus 18 untracked modules.
  - `seed_history.db`, `platform_state_snapshot.json` and `learning_memory.json` are tracked even though they are runtime state.
  - `.agents/mcp_config.json` and the ops plist hard-code another user's paths.
  - The two plist labels don't match.
- **W16. Docs drift:** the docs claim mandatory Telegram human approval, Ayrshare, Gemini 2.0 and a 3-hour cadence. None of those matches the code.
- **W17. Config sprawl:** 108 env vars.

---

## 4. What a "centralized content agent" should look like (target)

```
                 ┌──────────── Brand Brain (one orchestrator) ────────────┐
 Signals ──►     │ goals/KPIs · content calendar · memory (embeddings)     │
 (feeds, X,      │ LLM planner w/ tools: research, fact-check, script,     │
  HF, Reddit,    │ render, judge, publish, reply-draft, analyze            │
  changelogs)    └───────┬───────────────┬───────────────┬────────────────┘
                         ▼               ▼               ▼
                  Story Desk       Studio (render)   Distribution (adapters)
                  rank by novelty  faceless/brand    YT Shorts · TikTok · IG ·
                  + velocity       host, real        X · LinkedIn · Threads · TG
                  + fit            screen captures   one Account Registry
                         │               │               │
                         └──── Gates: grounding on RENDERED text, LLM judge,
                               AIGC labels, human approval for risky items ───┘
                                                         │
                                  Analytics ► experiments ► policy updates
```

Principles:
- **One scheduler.**
- **Fail closed:** no LLM means no post.
- **Every number on screen is traceable to the source.**
- **No real-person impersonation.**
- **A single platform-adapter interface.**
- **Every post is an experiment with measured outcomes.**

---

## 5. Recommended roadmap

**Phase 0: safety (1–2 days)**
1. Remove the CEO personas, voice clones and first-person scripts. Replace them with an original brand host or a faceless editorial format. Add AIGC labels on every platform.
2. Delete every hard-coded metric, poll and layer string. Draw only numbers extracted from the source, and run the grounding check on the rendered overlay text.
3. Lock down the API:
   - An API key on every mutating route, and bind to `127.0.0.1`.
   - A Telegram chat-ID allowlist and the webhook secret header.
   - No default HMAC secret.
4. Commit the current work on a branch. Untrack the runtime database and state files.

**Phase 1: make it real (week 1)**
5. One scheduler: keep a single daemon, and drop either Vercel cron or local publishing.
6. Set an LLM key and fail closed. Create one shared LLM client with retry, backoff and a model ID in config. Actually send the format prompts.
7. Connect the real accounts: Meta (IG and FB), YouTube Shorts and X, with R2 hosting. Start the TikTok app audit and stop inbox spam in the meantime.
8. Create `post_metrics`, schedule insights collection, and report inbox drafts as `draft`, not `published`.

**Phase 2: content that wins (weeks 2–3)**
9. Add a breaking-news fast lane, a recency filter, velocity scoring and the missing sources.
10. Upgrade the Studio:
    - Screen recordings of the announcement page or demo.
    - Real benchmark charts built from extracted tables.
    - Kinetic captions and better TTS.
    - Bitrate of at least 8 Mbps.
11. Write per-platform copy (no markdown) and use an LLM judge for the hook, scored against a reference set of top-performing AI-news hooks.

**Phase 3: the actual central agent (weeks 3–5)**
12. A planner LLM with tools (research, fact-check, render, publish, analyze) working against a content calendar and weekly KPIs.
13. An account registry and adapter interface. Merge the two publish paths.
14. An experiment framework: variant IDs per post (hook, style, time), bandit allocation, and weekly policy updates with expiry.
15. Split `webhook_server.py` and `pipeline.py`, add structured logs with run IDs, and add a health dashboard.
