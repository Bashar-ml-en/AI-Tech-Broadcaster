# TikTok Content Posting API audit: checklist

Prepared 5 December 2026. Nothing was submitted or published while preparing it.

Sources (TikTok for Developers, read 5 Dec 2026; pages last updated 25–30 Nov 2026):

- **CSG**: [Content Sharing Guidelines](https://developers.tiktok.com/doc/content-sharing-guidelines)
- **GS**: [Content Posting API: Get Started](https://developers.tiktok.com/doc/content-posting-api-get-started)
- **CI**: [Query Creator Info](https://developers.tiktok.com/doc/content-posting-api-reference-query-creator-info)
- **DP**: [Direct Post reference](https://developers.tiktok.com/doc/content-posting-api-reference-direct-post)
- **ARG**: [App Review Guidelines](https://developers.tiktok.com/doc/app-review-guidelines)
- **FAQ**: [Getting started FAQ](https://developers.tiktok.com/doc/getting-started-faq)

The audit form itself is behind a sign-in. Its exact fields could not be read, so check them in the Developer Portal before pasting from `submission.md`.

Status key: ✅ meets it today · ⚠️ partly meets it · ❌ does not meet it

---

## 0. The blocker to settle first: TikTok's intended-use policy

| Requirement | Status | Evidence and gap |
|---|---|---|
| The app must be for "a wide audience, not limited to internal groups/private use". CSG lists "a utility tool to help upload contents to the account(s) you or your team manages" as **not acceptable**. ARG also rejects apps for "private or personal use". | ❌ | The app posts only to the brand's own account. The privacy policy says so too: "We connect only accounts we own" (`src/public_pages.py:91`). The OAuth callback calls it "Autonomous Reel broadcasting" (`src/webhook_server.py:1100`). As built, it is exactly the use case CSG lists as unacceptable. |
| Each post needs the user's own action: privacy choice, interaction settings, explicit consent (CSG 2b, 2c, 5c). | ❌ | Posting is fully automatic. `_publish_to_tiktok_impl` picks the privacy level, settings and caption with no person involved (`src/publisher_tiktok.py:1010-1045`, `1084-1093`). The quality gate is described as replacing human approval (`src/quality_gate.py:4`). |

**What this means:** the UX gaps below can be fixed in code. This one is a product decision. TikTok's own wording suggests a single-brand autopilot will be rejected however polished the UI is. There are three realistic paths:

1. **Stay on Inbox drafts (no audit needed).** `video.upload` sends the video to the creator's TikTok inbox (`src/publisher_tiktok.py:558-649`). The user then picks privacy and posts it publicly inside the TikTok app. This is the supported route for "my own account" tools. Cost: one tap per post on the phone, and the pending-draft cap (`spam_risk_too_many_pending_share`). **Recommended until path 2 is real.**
2. **Make the product genuinely multi-creator.** Build a sign-in compose page where any creator connects their TikTok, reviews the AI-drafted, source-cited video, and posts it with the required UX. Then submit honestly as that product. This needs the code gaps in section 2 plus a public website for the product.
3. **Submit as is.** Not recommended. It contradicts CSG's stated intended use, and a rejection is on record for later attempts.

`submission.md` is written for path 2 because that is the only version TikTok's rules allow. Do not submit it until the product described there exists and is shown in the demo video.

---

## 1. App details and review package (ARG, FAQ)

| # | Requirement | Status | Evidence and gap |
|---|---|---|---|
| 1.1 | App name is custom, matches the app or website name, and does not reference TikTok or other social networks (ARG). | ⚠️ | The code calls the app "AI Tech Broadcaster" (`src/webhook_server.py:1100`) and the brand is "Era of AI" (`src/public_pages.py`, via `brand_name()`). Pick one name and use it for the portal app name, the website title and the callback page. |
| 1.2 | Official website is "externally facing, fully developed", not a landing or login page (ARG). | ❌ | The site root `/` serves the internal operator dashboard (`src/webhook_server.py:2100-2104`). The only public product pages are /privacy, /terms, /data-deletion and /links. A public home page is needed that explains the product. |
| 1.3 | Privacy Policy and Terms are linked on the website without opening a menu (ARG). | ⚠️ | The footer on public pages links both (`src/public_pages.py:74-75`). It is missing from `/`, which is the dashboard. |
| 1.4 | Privacy policy covers TikTok data handling. | ⚠️ | It covers "our own accounts" only (`src/public_pages.py:91-92`, `102-104`). For a creator-facing app it must say which TikTok data is read (`creator_info`: nickname, avatar, username, privacy options, open_id), where tokens are kept (`storage/tiktok_token.json`, chmod 600, `src/publisher_tiktok.py:252-262`), how long, and how a creator revokes access and deletes it. |
| 1.5 | Data deletion page covers TikTok tokens. | ⚠️ | It covers comments only (`src/public_pages.py:126-135`). Add: disconnecting deletes the stored TikTok token and open_id. Also link TikTok's own "Manage app permissions" setting. |
| 1.6 | Terms say content is AI-assisted. | ✅ | `src/public_pages.py:115-116`: "Content is produced with the help of AI tools". |
| 1.7 | Request only the scopes the app uses (ARG). | ⚠️ | The OAuth URL asks for `video.publish,video.upload,user.info.basic` (`src/publisher_tiktok.py:357`). Keep `video.upload` only if the Inbox flow is shown in the demo video. Otherwise remove it before review. Every product and scope you keep must appear in the video (ARG). |
| 1.8 | Web redirect URI is valid and registered. | ✅ | `https://ai-tech-broadcaster.vercel.app/api/auth/tiktok/callback`, handled at `src/webhook_server.py:1077-1110`. The default is set in `manage.py:586` and `src/publisher_tiktok.py:350`. |
| 1.9 | The domain shown in the demo video matches the website URL in the form (ARG). | ⚠️ | Possible once a public compose page exists on the same Vercel domain (or a custom domain). |
| 1.10 | First review is demonstrated with a sandbox in the Developer Portal (ARG). | ⚠️ | Needs a sandbox app plus the sandbox client key in the local `.env`. That is the user's step. This work did not read or edit `config/.env`. |
| 1.11 | Demo video: complete end-to-end flow, real UI, every product and scope. Up to 5 videos, 50 MB each (ARG). | ❌ | No posting UI to record yet. See `demo-video.md`. |
| 1.12 | Not a test, beta or incomplete app (ARG, FAQ). | ❌ | Tied to 0 and 1.2. |
| 1.13 | client_secret kept confidential, not in open source (CSG Technical 1). | ✅ | It is read from env only (`manage.py:585`). This work did not check whether the repo is public. Confirm that the repo has no committed secret. |

## 2. Required posting UX (CSG "Required UX Implementation")

There is no posting UI today. Everything below happens in server code, so almost every row is ❌. The fix is one compose page (web) that the creator uses for each post.

| # | Requirement | Status | Evidence and gap |
|---|---|---|---|
| 2.1 | Call `creator_info/query` each time the post page renders (CSG 1). | ⚠️ | It is called once per publish (`src/publisher_tiktok.py:994`, function at `462-478`) but not to render a page, because no page exists. |
| 2.2 | Show the creator's nickname (and avatar) so the user knows which account receives the post (CSG 1a). | ❌ | `creator_nickname` / `creator_avatar_url` are never shown. Only `creator_username` is stored (`src/publisher_tiktok.py:1024`). The avatar URL expires after 2 hours (CI). |
| 2.3 | If creator_info says the creator cannot post now, stop and tell them to try later (CSG 1b). | ⚠️ | Spam-risk errors trigger a 24-hour cooldown (`src/publisher_tiktok.py:69-137`, `815-837`). No user sees a message, though. Show it on the compose page and disable Post. |
| 2.4 | Check the video length against `max_video_post_duration_sec` (CSG 1c). | ❌ | The value is read in diagnostics only (`src/publisher_tiktok.py:733`) and never checked before upload. |
| 2.5 | Title is editable by the user; hashtags and preset text are editable (CSG 2a, 5b). Max 2200 UTF-16 units (DP). | ❌ | The caption is built automatically (`src/publisher_tiktok.py:427-449`). It truncates by Python characters, not UTF-16 units (`:442`). Emoji can count double. |
| 2.6 | Privacy dropdown with **no default**, options taken from `privacy_level_options`, user picks it (CSG 2b, DP `privacy_level_option_mismatch`). | ❌ | The code picks for the user: it prefers `PUBLIC_TO_EVERYONE` (`src/publisher_tiktok.py:1031-1041`), or uses the `TIKTOK_PRIVACY_LEVEL` env override (`:1010-1012`), and silently retries as `SELF_ONLY` (`:1105-1109`, `:1174-1178`). |
| 2.7 | Allow Comment / Duet / Stitch checkboxes, **all off by default**, greyed out when creator_info disables them (CSG 2c). | ❌ | The values are set in code. With creator_info they mirror the `*_disabled` flags; otherwise all interactions are on (`src/publisher_tiktok.py:1005-1007`, `1087-1090`). The user never chooses. |
| 2.8 | Commercial content disclosure toggle, off by default, with "Your brand" / "Branded content" (at least one must be ticked when on). Shows the "Promotional content" / "Paid partnership" label notices (CSG 3a). | ❌ | Not built. `brand_content_toggle` / `brand_organic_toggle` are never sent (`src/publisher_tiktok.py:1084-1093`). Needed even though Era of AI posts are normally unsponsored. The terms promise sponsored posts are labelled (`src/public_pages.py:120`). |
| 2.9 | Branded content cannot be private: disable "Only me" when Branded content is ticked (CSG 3b). | ❌ | Not built. |
| 2.10 | Consent line above the Post button: "By posting, you agree to TikTok's Music Usage Confirmation". With Branded content ticked, it also names the Branded Content Policy. Both are linked (CSG 4). | ❌ | Not built. |
| 2.11 | Preview of the video before posting (CSG 5a). | ❌ | Not built. The rendered MP4 exists on disk (`media.local_path`, `src/publisher_tiktok.py:872-885`) and can be served to a `<video>` tag. |
| 2.12 | Send nothing to TikTok until the user expressly consents (CSG 5c). | ❌ | Uploads start straight from the scheduler. Also, `manage.py tiktok-test` sends `video/init` probes with no consent step (`manage.py:733-756`). That is acceptable for a developer diagnostic, but it must not be in the demo. |
| 2.13 | Tell the user that processing may take a few minutes before the post appears (CSG 5d). | ❌ | Not built. |
| 2.14 | Show post status by polling `status/fetch` or using webhooks (CSG 5e). | ⚠️ | Polling exists (`src/publisher_tiktok.py:481-526`). Results only reach logs and the DB, so show them on the compose page. |
| 2.15 | No watermark, logo, link or promotional text added on top of the creator's content (CSG Watermark Guidelines, 5b). | ⚠️ | The renderer burns "@Eraof_Ai" into the footer (`src/video_synthesizer.py:981`) and adds a "Follow @Eraof_Ai…" end card (`:803`). For the brand's own videos that is creator content. For a multi-creator app it would be an app-added watermark on other people's posts. Remove both from videos made for other creators. Keep the "AI-generated" label (`:982`), which is a disclosure, not branding. |
| 2.16 | Photo posts show Allow Comment only (CSG 2c). | n/a | Video only (`src/publisher_tiktok.py:860-871` skips non-reel formats). |

## 3. API and technical requirements (DP, CI, CSG Technical)

| # | Requirement | Status | Evidence and gap |
|---|---|---|---|
| 3.1 | `privacy_level` is always one of the returned `privacy_level_options` (DP). | ⚠️ | When creator_info fails, the code still posts `SELF_ONLY` (`src/publisher_tiktok.py:1043-1045`), and the env override skips the check (`:1010-1012`). The UI should block posting when creator_info fails. |
| 3.2 | `is_aigc` sent for AI-generated video (DP). | ✅ | `"is_aigc": True` on every Direct Post (`src/publisher_tiktok.py:1092`). The caption adds "AI-generated video." (`src/caption_writer.py:118-119`) and the video footer says "AI-generated • Era of AI" (`src/video_synthesizer.py:982`). Keep all three. The demo should show the AI label on screen. |
| 3.3 | Use FILE_UPLOAD only for files on the user's device. Use PULL_FROM_URL from a verified domain for files already on your server (CSG Technical 2). | ❌ | The server uploads its own rendered file with FILE_UPLOAD (`src/publisher_tiktok.py:1094-1100`, inbox `:580`). Videos are already put on R2 (`src/r2_storage.py`). Verify that R2 domain or prefix under "Manage URL properties" and switch to `PULL_FROM_URL`. |
| 3.4 | Respect rate limits: creator_info 20/min, video/init 6/min per token (CI, DP). About 15 posts a day per creator across all clients (CSG). | ✅ | Volume is a few posts a day, and the cooldown stops on spam-risk errors (`src/publisher_tiktok.py:85-137`). |
| 3.5 | No silent fallback that changes what the user chose. | ❌ | Three automatic fallbacks: (a) public → `SELF_ONLY` retry (`src/publisher_tiktok.py:1105-1109`, `1174-1178`); (b) a public account is rerouted to an Inbox draft (`:1112-1130`, `1186-1204`); (c) the `dual` method also sends an Inbox copy (`:1276-1283`). After the audit, a failure should be shown to the user, not quietly changed. |
| 3.6 | Tokens refreshed and stored safely. | ✅ | Refresh at `src/publisher_tiktok.py:277-346`. Persisted with chmod 600 (`:252-262`). |
| 3.7 | Connection check before posting. | ✅ | `_check_tiktok` pings creator_info (`src/platform_connect.py:508-600+`); `manage.py tiktok-test` runs `diagnose_tiktok_connection` (`manage.py:708-770`). |

## 4. After the audit (not blockers)

- TikTok reviews in "several days to two weeks" (FAQ). Any later change to the integration must be reviewed again (FAQ).
- Once approved, the account owner sets the account to public (CSG). Unaudited apps can only post `SELF_ONLY`, and only for up to 5 users a day.
- The 24-hour active-creator cap comes from the usage estimate you enter in the form. For one brand plus early creators, a small number is honest.

## Out-of-scope observation (for a separate fix)

A reviewer who opens the website URL lands on the operator dashboard at `/` (`src/webhook_server.py:2100-2104`). Its control routes are protected: every POST and the sensitive GETs need `ADMIN_API_KEY` (`src/webhook_server.py:128-183`). The dashboard page itself and read-only routes such as `/api/posts` are public, and so is `/media`, which serves the staging folder (`src/webhook_server.py:121`). Before this domain goes in an audit form, move the dashboard off `/` and put a real public home page there.
