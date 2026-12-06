# TikTok audit form: text to paste

**Do not submit until every ❌ in `checklist.md` sections 1 and 2 is fixed and the demo video shows the result.** TikTok rejects incomplete and test apps (ARG, FAQ). It also rejects tools that only upload to "the account(s) you or your team manages" (CSG). This text describes the product that the checklist's path 2 would build: a compose page where a creator connects TikTok, reviews an AI-drafted video and posts it. If the product stays a single-brand autopilot, use Inbox drafts instead of submitting (see `checklist.md` section 0).

The form fields could not be read (the portal page needs a sign-in). The sections below follow ARG's list: app details, product and scope explanations, and review notes. Paste each section into the matching field. Replace every `{…}` placeholder first.

Placeholders:

- `{APP_NAME}`: one name used everywhere: portal, website title, OAuth callback page. Suggested: **Era of AI Studio**. Do not use "TikTok" or any other platform name.
- `{SITE_URL}`: the public home page, for example `https://ai-tech-broadcaster.vercel.app` or a custom domain. It must be the same domain shown in the demo video.
- `{CONTACT_EMAIL}`: public contact email (the same `CONTACT_EMAIL` the legal pages use).
- `{DAILY_CREATORS}`: honest usage estimate. Suggested: 10.

---

## App name

```
{APP_NAME}
```

## Category

```
News / Content creation tools
```

## Website, Privacy Policy, Terms of Service

```
Website:         {SITE_URL}
Privacy Policy:  {SITE_URL}/privacy
Terms of Service:{SITE_URL}/terms
Data deletion:   {SITE_URL}/data-deletion
```

## App description (short, about 120 words)

```
{APP_NAME} helps creators who cover AI and technology news turn official announcements into short, accurate vertical videos. It watches official sources (AI lab blogs, company newsrooms, release notes and papers) and drafts a short video and caption for each announcement. Every number and claim in the draft comes from the linked official source. Videos are made with AI tools, so each one is marked as AI-generated on screen, in the caption and through TikTok's AI-generated content label.

The creator reviews each draft on our website and can edit the caption and hashtags. They choose who can view the post and which interactions to allow, then post it to their own TikTok account. Nothing is posted without that review and the creator's explicit confirmation.
```

## Products and scopes: how each one is used

### Login Kit, `user.info.basic`

```
Used once, when the creator connects their TikTok account on {SITE_URL}. We store the creator's open_id with their access and refresh tokens so we can post on their behalf when they press Post. We do not read their followers, videos or messages.
```

### Content Posting API, Direct Post, `video.publish`

```
On the compose page we call creator_info/query every time the page loads. We show the creator's avatar and nickname so they can see which account will receive the post. Their privacy options fill the "Who can view this video" dropdown, which has no default value. The Allow Comment, Duet and Stitch checkboxes start unchecked and are disabled when the account has them turned off. We check the video length against max_video_post_duration_sec. If the creator cannot post right now, the Post button is disabled and we ask them to try again later.

The compose page shows a full preview of the video. Title and hashtags are editable. A commercial content disclosure toggle is off by default and offers "Your brand" and "Branded content"; the matching label notice appears when either is ticked. Branded content cannot be set to "Only me". The Music Usage Confirmation line (plus the Branded Content Policy when it applies) appears above the Post button.

Only after the creator presses Post do we call video/init with the creator's choices and is_aigc=true. The video is pulled from our verified domain (PULL_FROM_URL). We then poll status/fetch and show the result on the page, with a notice that processing can take a few minutes. We add no watermark, logo, link or promotional text to the video.
```

### Content Posting API, Upload to Inbox, `video.upload` (keep only if you keep the Inbox option and show it in the video)

```
Optional "Send to TikTok drafts" button on the same compose page. It uploads the reviewed video to the creator's TikTok inbox so they can finish editing and post it inside the TikTok app. We show a message telling them to open TikTok to complete the post.
```

## How the content is made and reviewed (use case / review notes)

```
1. Sources. We monitor official sources only: AI lab and company blogs, newsrooms, release notes and research papers. Every draft keeps a link to its source.

2. Drafting. An AI model writes a short script and caption from the source text. A grounding check compares every number and named claim with the source. A draft with a figure that is not in the source is blocked and never shown to the creator. The video is put together from AI-generated and licensed visuals, on-screen text and a synthetic voice.

3. Disclosure. Every video carries an on-screen "AI-generated" label. The caption ends with "AI-generated video." and a source credit. The post is sent with is_aigc=true so TikTok shows its own AI-generated label. We never present AI-generated people as real people.

4. Human review. Drafts wait on the compose page. The creator watches the preview, edits the caption and hashtags, chooses privacy and interaction settings and the commercial disclosure, and presses Post. No video goes to TikTok without that action.

5. Corrections. If a source changes or we find an error, the creator is told, and our terms commit to correcting or removing it.
```

## Data handling

```
TikTok data we store: open_id, access token, refresh token, token expiry, granted scopes, and the creator's username and nickname for display. Tokens are stored on our server in a file readable only by the service account. They are never shown in the browser, logs or URLs. The client secret stays on the server and is not in any public code.

TikTok data we read but do not keep: avatar URL (shown on the compose page only; it expires after 2 hours), privacy level options, interaction settings and max video duration from creator_info. We fetch these fresh each time the compose page loads.

Use: only to post the videos the creator approves and to show the post status. We do not sell or share TikTok data, use it for advertising, or use it to train AI models.

Deletion: the creator can disconnect on {SITE_URL}, which deletes their tokens and open_id immediately. They can also revoke access in TikTok under Settings > Security > Manage app permissions, or email {CONTACT_EMAIL}; we delete everything within 30 days. Details at {SITE_URL}/data-deletion.
```

## Usage estimate (sets your active-creator cap)

```
About {DAILY_CREATORS} creators per day at launch, each posting 1 to 3 videos a day, well under TikTok's posting limits.
```

## Demo video notes (paste into the review notes with the upload)

```
The video shows the full flow on {SITE_URL} with a sandbox TikTok account: connecting via TikTok Login, the compose page loading creator_info (nickname and avatar), choosing privacy from the account's options (no default), the interaction checkboxes, the commercial content toggle and its label notices, the consent line, the video preview, pressing Post, the status shown on the page, and the resulting post in the TikTok app with the AI-generated label.
```

---

## Honesty checks before you paste

Each statement above has to be true on the day you submit. Tick these against the live site:

- [ ] A creator other than Era of AI can sign in and use the compose page. If not, the description is false. Do not submit; use Inbox drafts.
- [ ] Nothing posts to TikTok without the Post button (the scheduler no longer calls Direct Post on its own).
- [ ] The grounding check (`src/grounding.py`: every number in generated copy must appear in the source) still runs on every draft.
- [ ] `PULL_FROM_URL` is live and the domain or prefix is verified in "Manage URL properties". Otherwise say FILE_UPLOAD.
- [ ] `/privacy` and `/data-deletion` contain the TikTok data paragraphs above. Today they cover owned accounts only.
- [ ] The video has no app-added "@Eraof_Ai" handle or "Follow" end card for other creators' posts.
- [ ] The Disconnect button exists and deletes the token.
- [ ] Scopes in the portal match the sections you pasted (remove `video.upload` if you dropped Inbox).
