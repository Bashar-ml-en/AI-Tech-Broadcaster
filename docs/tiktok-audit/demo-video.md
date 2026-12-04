# Demo video: recording script

TikTok asks for at least one video (up to 5, 50 MB each) that shows the complete end-to-end flow in the real UI, with every product and scope you requested. For a web app, the domain in the address bar must match the website URL in the form (ARG). The first review should use a **sandbox** app from the Developer Portal.

This script assumes the compose page from `checklist.md` section 2 exists. Until it does, there is nothing compliant to record. Do not record `manage.py tiktok-test` or the scheduler: they post without consent.

## Before recording

1. In the Developer Portal, create a **Sandbox** for the app. Add your test TikTok account as a sandbox target user.
2. Put the sandbox client key and secret into your local `config/.env` yourself. (This prep did not read or edit `.env`.)
3. Keep `PUBLISH_MODE` unchanged for the brand pipeline. Run the compose page against the sandbox app only, so the recording cannot post anything from Era of AI's live account.
4. Set the test TikTok account to **private**. Unaudited and sandbox apps can only post `SELF_ONLY` to private accounts.
5. Have one finished draft ready: a 20–40 second video with its source link and the on-screen "AI-generated" label.
6. Recorder: macOS **Cmd+Shift+5** → "Record Selected Portion" around the browser window. Use 1080p with the cursor visible. To fit under 50 MB, export or compress it:

```bash
ffmpeg -i raw.mov -vf "scale=-2:1080" -c:v libx264 -crf 28 -preset slow -an demo.mp4
```

7. Browser: a clean profile, zoom at 100%, no other tabs or bookmarks bar, and the address bar visible the whole time.
8. Have a phone with the TikTok app signed in to the sandbox account ready for the last scene. Record it with the iPhone screen recorder, or mirror it with QuickTime → New Movie Recording → select the iPhone.

## Shot list (about 3–4 minutes, one take per scene is fine)

| # | Show on screen | Say or caption (optional text overlay in the edit) |
|---|---|---|
| 1 | Address bar showing `{SITE_URL}`. Public home page with the Privacy and Terms links visible without opening a menu. | "{APP_NAME} at {SITE_URL}." |
| 2 | Click **Connect TikTok**. The TikTok authorization screen lists the requested scopes. Approve it. You land back on the site, connected. | "Login Kit: user.info.basic and video.publish (plus video.upload if used)." |
| 3 | Drafts list. Each draft shows its headline, official source link and an "AI-generated" badge. Open one. | "Drafts come from official sources only." |
| 4 | Compose page loads. **Pause on the creator avatar and nickname** from creator_info. | "creator_info is queried each time the page loads." |
| 5 | Play the **video preview** for a few seconds. Point at the on-screen AI-generated label and the source line. Show that no extra app watermark is added. | "Preview before posting." |
| 6 | Click into the **title / caption** and edit a word and a hashtag. | "Title and hashtags are editable." |
| 7 | Open **Who can view this video**. It starts empty. Show that the options match the account's own options (only "Only me" or "Followers" for a private sandbox account). Pick one. Before picking, hover the Post button to show it is disabled. | "No default privacy; options come from privacy_level_options." |
| 8 | **Allow Comment / Duet / Stitch** all start unchecked. Tick Comment. If the account has one disabled, show it greyed out. | "Interactions off by default." |
| 9 | Turn on **Disclose commercial content**. Post goes disabled until a box is ticked; hover to show the message. Tick "Your brand" → "Promotional content" notice. Tick "Branded content" → "Paid partnership" notice, the "Only me" option becomes disabled, and the consent line adds the Branded Content Policy. Untick both and switch the toggle off again. | "Commercial disclosure and label notices." |
| 10 | Zoom on the consent line above Post: "By posting, you agree to TikTok's Music Usage Confirmation". Click the link briefly to show it opens TikTok's page. | "Consent shown before posting." |
| 11 | If the video is longer than the account's max duration, show the error. Otherwise state it in a caption. Optional: show the "you can't post right now, try later" state if you can trigger it safely. | "Duration and posting-cap checks." |
| 12 | Press **Post**. The status line appears: "Uploading → Processing… it can take a few minutes to appear on your profile" → "Posted". | "Upload starts only after Post. Status polled from status/fetch." |
| 13 | (Only if `video.upload` is kept.) On another draft, press **Send to TikTok drafts** and show the message telling the creator to finish in the app. | "Upload to Inbox." |
| 14 | Phone: open TikTok → profile → the new private video. Open it and show the caption and the **"Creator labeled as AI-generated"** tag. | "Result on TikTok with the AI label." |
| 15 | Back on the site: **Disconnect TikTok** → confirmation that tokens were deleted. | "Creator can disconnect and delete data." |

## After recording

- Watch it once with the checklist open and tick off each CSG item from section 2.
- Make sure no token, client key, `.env`, terminal or dashboard is visible in any frame.
- Delete the sandbox test post from the phone afterwards if you like. It is private (`SELF_ONLY`) either way.
- Upload under "App review" together with the text from `submission.md`.
