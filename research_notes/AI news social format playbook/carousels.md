# Carousel / Multi-Image Feed Post Formats (Instagram primary; TikTok, LinkedIn, Facebook, Threads, X for comparison), late 2025 – 2026

Context: the current system renders a fixed 7-slide 1080x1080 deck. Research date: 2026-11-30. Evidence labels: **[OFFICIAL]** = platform or executive statement; **[3P-CORR]** = third-party correlational study (vendor data, not causal); **[OLDER]** = evidence from before 2025; **[GUIDE]** = practitioner guidance with no dataset behind it.

---

## 1. Slide count: what performs best for reach, engagement, saves and shares?

### Takeaway
The only 2025–26 slide-count dataset found (PostEverywhere, about 1,000+ carousels) shows engagement rising with slide count: 2-3 slides +5%, 4-6 +13%, 7-10 +17% against each account's own baseline. Older Socialinsider data (millions of carousels) also shows 10-slide carousels doing best. No study measured 11–20 slides. A 7-slide deck sits inside the best-measured range, but a variable 7–10 slide length is better supported than a fixed 7.

### Cited Findings
- **[3P-CORR, 2025–26] PostEverywhere "Instagram Format Study 2026".** More than 14,000 Instagram posts scheduled through the tool, December 2025 – October 2026: 9,000+ Reels, 3,500+ single images, 1,000+ carousels. Eligible accounts had at least 15 posts with results. Engagement (likes, comments and other reported interactions) was measured at least 3 days after posting, and each post was compared with the median of the same account's 20 nearest posts.
  - Results by slide count: **2-3 slides +5%** (flagged as early data, under 300 posts; 37% beat the account's usual post), **4-6 slides +13%** (46% beat it), **7-10 slides +17%** (46% beat it).
  - Data stops at 10 slides because the tool only schedules up to 10. The study measures engagement, not reach. — [PostEverywhere](https://posteverywhere.ai/blog/instagram-carousel-best-practices)
  - Caveat: the article's stated publication date (2026-02-13) comes before the end of its own data window (October 2026), so the page was probably updated after publication.
- **[3P-CORR, OLDER, pre-2025] Socialinsider Instagram Carousel Study.** 22,360,021 posts, of which 2,949,312 were carousels; the exact date isn't shown in the snippets, and the study predates the 20-slide cap.
  - Carousels using all 10 slides averaged **above 2% engagement**.
  - Most carousels have 2–4 slides: **33.10% have two slides and 19.69% have three**. Only **6%** use all 10.
  - Mixed video-and-image carousels had the highest engagement rate, **2.33%**, against a 1.92% carousel average, 1.74% for images and 1.45% for videos. — [Socialinsider PDF](https://www.socialinsider.io/data-geeks/Instagram-Carousel-Study.pdf); [Search Engine Journal summary](https://www.searchenginejournal.com/instagram-carousels/379311/)
- **[3P-CORR, OLDER, 2017–2020] Bannersnack data.** Using more slides raised average engagement rate "by up to 2%". — [TweakYourBiz](https://tweakyourbiz.com/posts/ig-carousel-posting)
- **[OFFICIAL] Slide cap.** Instagram allows 2 to 20 slides in-app; the cap was raised from 10 to 20 in August 2024. Many schedulers and API paths still cap at 10. — [PostEverywhere](https://posteverywhere.ai/blog/instagram-carousel-best-practices)
- **[3P-CORR, 2025] Socialinsider 2026 benchmark page** recommends longer carousels "for value", but it publishes no slide-count data. — [Socialinsider benchmarks](https://www.socialinsider.io/social-media-benchmarks/instagram)
- **[GUIDE] "Sweet spot" claims.** A 2026 dev.to guide calls 7-10 slides the sweet spot. I could not trace this to a primary dataset. — [dev.to](https://dev.to/fermainpariz/how-to-create-instagram-carousel-posts-that-get-saved-and-shared-2026-guide-1jjm)

### Inferences
- Engagement rises with slide count up to 10 in both the old and the new data. The 2-3 slide bucket is clearly weaker. Fixed 7 sits at the low end of the best-measured bucket (7–10).
- More slides plausibly raise engagement through extra dwell time and more chances for the "second-chance" reshow (section 3). The data doesn't show whether this holds per slide added or only up to some point.
- A 2-3 slide format fits only very short breaking news. For explainers and roundups, 8–10 slides is the best-supported target. Going beyond 10 is an untested experiment and should be A/B tested in-house.
- Spec suggestion: make slide count content-driven, minimum 5 and default range 7–10, with an opt-in 12–15 for "cheat sheet" or "roundup" types tracked as an experiment arm.

### Gaps
- No 2025–26 study measured 11–20 slides.
- No study broke out reach, saves or shares by slide count. PostEverywhere measures engagement only.
- No niche-specific (tech/AI) slide-count data was found.

---

## 2. Dimensions: 4:5 vs 1:1 vs 3:4 (1080x1440), and the 2025 profile grid change

### Takeaway
Square 1080x1080 is the worst choice in 2025–26: it takes the least feed height and gets cropped on the 3:4 profile grid. Instagram has accepted native 3:4 photos, including carousels, since May 29, 2025. 3:4 is the tallest feed option and matches the grid tile exactly. 4:5 (1080x1350) remains the most widely recommended safe default. Either 4:5 or 3:4 beats 1:1; 3:4 is the better fit if the upload path supports it.

### Cited Findings
- **[OFFICIAL] 3:4 support.** Adam Mosseri announced native 3:4 photo support on Threads on May 29, 2025, for single photos and carousels. His reasoning was that "almost every phone camera defaults to" 3:4. Maximum width stays 1080 px, which makes a 3:4 upload 1080x1440. Before this, vertical images were limited to 4:5. — [PetaPixel](https://petapixel.com/2025/05/29/instagram-finally-adds-support-for-34-aspect-ratio-photos); [9to5Mac](https://9to5mac.com/2025/05/29/instagram-changes-standard-photo-aspect-ratio/)
- **[OFFICIAL, via press] Profile grid change.** The profile grid moved from square to vertical **3:4** tiles in early 2025 and rolled out gradually. Mosseri said most uploaded content is already vertical. Older square posts get trimmed in the grid, and users can reposition the thumbnail via ... > Edit > Adjust Preview.
  - Buffer recommended 1080x1350 for feed posts and keeping key elements inside a centred 1080x1080 area for users who still see the square grid. — [Buffer, Feb 26 2025](https://buffer.com/resources/instagram-grid/)
- **Grid crop conflict.** One source describes the grid crop as 1012x1350, which is 3:4 cut from a 4:5 post. The grid crops every post to 3:4 regardless of the uploaded ratio. — [Kapwing](https://www.kapwing.com/resources/instagrams-new-grid-layout-size-and-dimensions-2025/); [Metricool size guide](https://metricool.com/instagram-image-size/)
- **[OFFICIAL, Meta dev docs via guides] Carousel shape.** Every carousel slide takes the shape of the first slide, so the cover sets the ratio for the whole deck. Carousels can be 4:5, 3:4 or 1:1. Only the first slide appears in the grid. — [PostEverywhere](https://posteverywhere.ai/blog/instagram-carousel-best-practices); [Kapwing](https://www.kapwing.com/resources/instagrams-new-grid-layout-size-and-dimensions-2025/)
- **Conflict on upload limits.** Metricool states uploads are still capped at 1080x1350 maximum, which conflicts with the 1080x1440 3:4 support. Sked recommends 3:4 for most posts in 2026, while several guides still default to 4:5 with a 3:4 safe zone. — [Metricool](https://metricool.com/instagram-image-size/); [Sked Social](https://skedsocial.com/en-au/blog/best-instagram-image-and-video-size-recommendations)
- **TikTok photo mode** uses 1080x1920 (9:16) images. — [Buffer TikTok carousel guide](https://buffer.com/resources/tiktok-carousel/); [SocialRails](https://socialrails.com/sizes/tiktok/carousel)

### Inferences
- Feed display height comparisons are geometry, not measured studies:
  - 3:4 is 33% taller than 1:1 and about 6.7% taller than 4:5.
  - 4:5 is 25% taller than 1:1.
- Recommended spec: render a **1080x1440 (3:4) master**.
  - If the publishing path (Graph API or scheduler) rejects 1440 height, fall back to 1080x1350 with all text inside a centred 1012x1350 (3:4) safe zone, so nothing is lost in the grid crop.
  - Also keep critical text off the outer ~60 px for UI overlays (the dots indicator and the caption overlay in the Reels viewer).
- Cover design has to work as a 3:4 grid tile. The headline should sit in the vertical middle band, and nothing important should be within about 34 px of the left or right edge on a 4:5 render.
- The same 3:4 master can be letterboxed or extended to 9:16 for TikTok photo mode. Better: render a separate 1080x1920 variant with larger text.
- Moving off 1:1 is the highest-confidence change in this whole note.

### Gaps
- No official Instagram help-center page confirming 1080x1440 as the Graph API (Content Publishing) carousel maximum was found. Verify against the Meta developer docs before shipping.
- No controlled study compares engagement by aspect ratio.

---

## 3. Carousel vs Reels vs single image: reach and engagement, second-chance reshow, music, video slides

### Takeaway
2025–26 large-sample studies agree that carousels lead on engagement rate and saves, and beat single images on every metric. Reels lead on reach and shares in most datasets, though one dataset (Fanpage Karma) found carousels ahead on reach as well. Mosseri has confirmed officially that unswiped carousels get a second chance in feed starting at slide 2, and that carousels with music can surface in the Reels viewer.

### Cited Findings
**Engagement and reach by format (Instagram)**
- **[3P-CORR] Buffer, 2026 State of Social Media Engagement** (45M–52M+ posts; published March 19, 2026; median engagement as a percentage of reach):
  - Carousels **6.90%**, Stories 5.1%, single images 4.4%, Reels **3.31%**. Carousels earn **109% more engagement per person reached** than Reels.
  - Reach: Reels reach **1.36x** as many people as carousels and **2.25x** as many as single images. The reach figures come from a separate set of 4M+ posts, January 2022 – October 2024, partly **[OLDER]**.
  - Buffer data covers only Buffer users. — [Buffer format study](https://buffer.com/resources/data-best-content-format-social-media/); [Buffer state of engagement](https://buffer.com/resources/state-of-social-media-engagement-2026/); [Buffer reach analysis](https://buffer.com/resources/instagram-reach-engagement-analysis/)
- **[3P-CORR] Socialinsider 2026 Instagram Benchmarks.** 67.5M posts from 579K+ brand accounts, organic only, Jan 2024 – 2026. Engagement rate is (likes + comments) / followers.
  - Engagement rate: carousels **0.55%** (2024 and 2025), Reels 0.52% (2025), images 0.37% (2025, down about 18%). Q3 2026: carousels 0.50%, Reels 0.48%, images 0.35%.
  - Saves per post: carousels 8 vs Reels 7 at 10–50K followers, and **35 vs 22** at 50–100K.
  - Views per post: carousels are higher at every account size, e.g. **4,275 vs 2,460 for Reels at 10–50K** and 11,597 vs 6,095 at 50–100K.
  - Comments per post: Reels lead.
  - Internal inconsistencies: the intro says 35M posts while the methodology says 67.5M, and the YoY decline percentages don't match the table. — [Socialinsider benchmarks](https://www.socialinsider.io/social-media-benchmarks/instagram)
- **[3P-CORR] Socialinsider, Oct 2025 – Mar 2026, 21.3M posts.** Median saves: carousels **37**, Reels 35, images 10. Median shares: Reels **5**, carousels 3. Comments: Reels lead with 33. This comes from a search snippet; I did not fetch the page itself. — [Socialinsider](https://www.socialinsider.io/blog/instagram-benchmarks/)
- **[3P-CORR] Metricool 2026 Instagram Study.** About 24.4M posts from about 375K accounts, comparing Jan–Feb 2025 with Jan–Feb 2026; published mid-June 2026.
  - Carousels earn about **9x more saves** than single images and beat single images on every major metric.
  - Brands published about 24% more carousels in 2026, so there is more competition for the format.
  - Instagram carousels get about 4.7x the views and 5.8x the interactions of TikTok carousels.
  - A Metricool newsletter says Reels reach **29% more** people than carousels. — [Metricool press release](https://metricool.com/press-release-instagram-study-2026/); [Metricool newsletter](https://newsletter.metricool.com/p/instagram-tell-me-your-goal-and-i-ll-tell-you-what-can-help); [eMarketer](https://www.emarketer.com/content/carousels-questions-drive-instagram-engagement)
- **[3P-CORR] Metricool x HypeAuditor.** 700M posts, Jan–Jun 2025. Reels drive higher reach for accounts **under 50K followers**. — [Inman summary](https://www.inman.com/2026/07/06/latest-data-reveals-social-media-engagement/)
- **[3P-CORR] Fanpage Karma.** About 700K posts on TikTok and Instagram, Jan 1 – May 31, 2025; methodology not described.
  - Instagram carousels vs Reels: carousels **+13% reach**, about 1.5x engagement rate, 50%+ more likes per reach, and **shares virtually identical**. — [Fanpage Karma](https://www.fanpagekarma.com/insights/carousel-vs-video-performance-tiktok-instagram/)
- **CONFLICT on reach.** Fanpage Karma has carousels at +13% reach vs Reels. Buffer has Reels at +36% vs carousels, and Metricool has Reels at +29%. Socialinsider's "views" metric also favours carousels, possibly because each slide view counts; Instagram's view definition for carousels is not stated. Treat the reach question as unresolved. Reels probably win non-follower reach for small accounts.
- **[3P-CORR] PostEverywhere.** 2025–26 within-account engagement: Reels +14%, carousels +13%, single images −1%. Reels and carousels are about even within the same account. Carousels beat single images by +15%. — [PostEverywhere](https://posteverywhere.ai/blog/instagram-carousel-best-practices)
- **[3P-CORR] Counterpoint.** A late-2025 case from two brands found Reels about 68% higher in engagement than static posts. This is a small sample. — [ManyChat](https://manychat.com/blog/when-to-use-each-instagram-content-format/)

**Second-chance reshow, music, sends (official)**
- **[OFFICIAL] Second-chance reshow.** Mosseri said in an Instagram Reel that when someone sees a carousel without swiping, Instagram sometimes shows it again opening on the **second slide**. He also said carousels tend to get more reach than single photos partly because of this. **[OLDER, Oct 2024]** — [ccstartup](https://ccstartup.com/blog/2024/10/21/why-instagram-carousels-sometimes-start-on-the-second-slide/)
- **[OFFICIAL, 2026] Colin and Samir interview** (reported November 3, 2026):
  - Mosseri reiterated the second-slide reshow.
  - He said a **carousel with music added can appear in the Reels viewer**, which adds a distribution surface. The article has no direct quote for this point.
  - He called carousels "a deeper, richer format" that "drives more engagement even beyond time spent."
  - He named **sends per reach** (DM shares divided by views) as among the most important metrics for reaching non-followers and for new creators. — [Uppbeat](https://uppbeat.io/blog/creator-news/whats-working-on-instagram-right-now-carousels-and-sends-says-adam-mosseri)
- **Mixed video-and-image carousels** had the highest engagement rate (2.33%) in the older Socialinsider study **[OLDER]**. Mixed media is still supported. — [Socialinsider PDF](https://www.socialinsider.io/data-geeks/Instagram-Carousel-Study.pdf); [PostEverywhere](https://posteverywhere.ai/blog/instagram-carousel-best-practices)

**Other platforms (comparison)**
- **LinkedIn document/carousel posts [3P-CORR]:**
  - Buffer 2026: median engagement **21.77%**, the highest of any format on any platform, against video 7.35%, images 6.52% and text 3.18%. — [Buffer](https://buffer.com/resources/data-best-content-format-social-media/)
  - Metricool reports a 37.82% *average* for LinkedIn multi-image posts; this comes from a search summary and I did not fetch the page. A LinkedIn dataset reports multi-image (15,450 posts) at 2.43% median vs single image (91,568 posts) at 2.13%. — [Ordinal (search summary)](https://www.tryordinal.com/blog/social-media-images)
- **Facebook [3P-CORR]:** Buffer 2026 has images at 5.20% median, ahead of video 4.84% and text 4.76%; multi-photo is not broken out. The only multi-photo vs single-photo evidence is **[OLDER]** and anecdotal: Jon Loomer's 2014 test, and an MTV Roadies case of 33 photo posts vs 100 album posts. — [Buffer](https://buffer.com/resources/data-best-content-format-social-media/); [Jon Loomer](https://www.jonloomer.com/multiple-image-facebook-post-reach/); [Convince & Convert](https://www.convinceandconvert.com/social-media/multiple-photo-posts-increased-clicks-1290-facebook-case-study/)
- **Threads [3P-CORR]:** Buffer 2026 has images at 4.55% median, behind video 5.55% and ahead of text 2.79%. Replying to comments gives a +42% lift. Multi-image is not broken out. — [Buffer](https://buffer.com/resources/data-best-content-format-social-media/)
- **X [3P-CORR]:**
  - Buffer 2026: images 3.40% median vs text 3.56%, so images give no advantage. — [Buffer](https://buffer.com/resources/data-best-content-format-social-media/)
  - Ordinal (87,528 posts, Jan 2024 – May 2026): threads 1.89%, image posts 0.99%, video 0.53%. A second Ordinal article gives about 0.79% for images, which conflicts with the first. — [Ordinal](https://www.tryordinal.com/blog/twitter-x-engagement-data-study)

### Inferences
- On Instagram, carousels are the save engine. Reels are the reach engine for small accounts. Shares are roughly even to Reels-favoured.
- An AI-news brand should run carousels and Reels side by side, not replace one with the other.
- **Slide 2 must work as a standalone hook**, because the reshow opens there. Spec suggestion: slide 2 restates the headline claim or gives the single most surprising fact, rather than starting a dependent explanation.
- Adding licensed music to carousels may unlock Reels-viewer distribution. The Graph API may not support music on carousels (unverified), which could need a manual or scheduler workaround.
- Including one short video slide, such as a demo clip of an AI tool, is supported by older evidence only. It is worth an A/B experiment arm.
- LinkedIn PDF carousels are worth repurposing to: same deck, exported as PDF, at 4:5 or 1:1.
- On X, Threads and Facebook there is no evidence that multi-image beats single image. Post 1–4 key slides there, or a single summary card.

### Gaps
- No Hootsuite, Emplifi, Dash Hudson or Sprout 2025–26 carousel-specific figures surfaced in searches. The Dash Social H2 2025 PDF exists but its carousel numbers weren't extractable: [Dash Social PDF](https://pages.dashsocial.com/hubfs/social-media-benchmark/2025/H2/instagram.pdf).
- No data on how many users reach the last slide (swipe-through), or how often the second-chance reshow happens.
- Whether music-on-carousel can be set through the Instagram Graph API is unverified.
- Instagram's definition of "views" for carousels is not documented in these sources.

---

## 4. Structure templates: cover, text density, slide 2, last-slide CTA, lists, tables, cheat sheets

### Takeaway
No 2025–26 large-sample study quantifies cover design variables, words per slide, or CTA placement. The guidance here is practitioner consensus.

The consensus template:
1. Cover: a 8–10-word promise with high contrast, framed as "unfinished".
2. Slide 2: a standalone hook.
3. Body: one idea per slide, numbered.
4. Final slide: a single save or send CTA.

Mosseri's emphasis on sends argues for "send this to…" CTAs.

### Cited Findings
- **[GUIDE] Cover design.** PostEverywhere's guidance:
  - Answer "Is this for me?" and "What do I get if I swipe?" at a glance.
  - Keep cover text to about **8–10 words**, with one strong image or bold graphic and one message.
  - Make the cover feel unfinished, e.g. a cropped diagram, a partial checklist ("Step 1 of 7"), a numbered promise, or a surprising real figure. — [PostEverywhere](https://posteverywhere.ai/blog/instagram-carousel-best-practices)
- **[GUIDE] Slide 2 as a hook.** Make the second slide engaging on its own because of the reshow. — [Fanpage Karma](https://www.fanpagekarma.com/insights/carousel-vs-video-performance-tiktok-instagram/); [Planoly](https://planoly.com/blog/instagram-carousels-are-making-a-comeback)
- **[GUIDE] Text density.** Use large text and one idea per slide, and split any slide that needs a paragraph into two. No numeric words-per-slide limit was found in any data source. — [PostEverywhere](https://posteverywhere.ai/blog/instagram-carousel-best-practices)
- **[GUIDE] Last slide.** Put the main CTA on the last slide, after the value has been delivered, and ask for a single action (save, send, comment or profile visit). Examples: "Save this for the next time you…" and "Send this to the person who handles…". — [PostEverywhere](https://posteverywhere.ai/blog/instagram-carousel-best-practices)
- **[OFFICIAL] Sends per reach** is a key ranking and growth metric for non-follower reach. — [Uppbeat](https://uppbeat.io/blog/creator-news/whats-working-on-instagram-right-now-carousels-and-sends-says-adam-mosseri)
- **[3P-CORR] Saves favour carousels** (Socialinsider; Metricool's 9x vs single image). This supports reference-style "cheat sheet" content, which people save for later. — [Socialinsider](https://www.socialinsider.io/social-media-benchmarks/instagram); [Metricool](https://metricool.com/press-release-instagram-study-2026/)

### Inferences (proposed rendering spec for AI-news carousels; not directly tested)
**Proposed slide sequence:**
- **Cover (slide 1):**
  - Headline of 6–10 words, at least 90 px type at 1080 wide, maximum 3 lines.
  - Strong contrast (WCAG AA or better).
  - A numeric promise ("5 AI launches this week", "GPT-x vs Claude vs Gemini: 6 benchmarks").
  - Brand mark small; a swipe cue (an arrow or "1/9").
  - Text centred within the 3:4 safe zone.
  - Faces: no 2025–26 data was found. Logos or product UI are likely clearer for tech news; test faces as an experiment arm.
- **Slide 2:** a standalone hook, i.e. the single biggest takeaway or stat, readable without slide 1.
- **Body slides (3 to N−1):**
  - One item per slide, numbered "03/09".
  - About 15–40 words (the bounds are my inference).
  - At least 40 px body text.
  - A source line at the bottom (helps trust for AI news).
- **Benchmark or comparison table slide:**
  - Maximum 4 columns by 5 rows, with the winning cell highlighted.
  - These are the most "saveable" assets for tech audiences (inferred from the saves data).
- **Optional "cheat sheet" summary slide:** the whole deck condensed onto one slide, placed second to last, which gives people a reason to save.
- **Final slide:** one CTA. Alternate "Send this to a friend who uses ___" (targets sends per reach) with "Save for later" (targets saves), and tag the CTA variant in metadata for the experiment system.

**Deck types:**

| Type | Slides | Content |
|---|---|---|
| Breaking | 3–5 | Short news item |
| Explainer | 7–9 | One topic explained |
| Weekly roundup / cheat sheet | 10 | Several items or a reference sheet |
| Experimental | 12–15 | Experiment arm only |

### Gaps
- No quantitative study on cover headline length, faces vs no faces, contrast, or "save this" cues on Instagram for 2025–26.
- No data on swipe-through drop-off per slide.
- No tech/AI-niche carousel benchmark was found.

---

## 5. TikTok photo mode / photo carousels

### Takeaway
The evidence conflicts:
- Fanpage Karma (H1 2025) found TikTok carousels match video on reach (+3%) and lead on engagement (+81%) and likes, but get about a third fewer shares.
- Buffer 2026 found the opposite on engagement rate: video at 3.39% is about 77% higher than carousels and photos at 1.92%.
- Metricool reports Instagram carousels far outperform TikTok carousels.

Treat TikTok photo mode as a cheap repurpose of the Instagram deck, not a primary format.

### Cited Findings
- **[3P-CORR] Fanpage Karma** (about 700K posts, Jan–May 2025): TikTok carousels vs video show reach +3%, engagement +81%, likes +82%, and **shares about one third lower**. — [Fanpage Karma](https://www.fanpagekarma.com/insights/carousel-vs-video-performance-tiktok-instagram/)
- **[3P-CORR] Buffer 2026:** TikTok carousels and photo posts have a median engagement rate of **1.92%**, against **3.39%** for video. — [Buffer](https://buffer.com/resources/data-best-content-format-social-media/)
- **[3P-CORR] Metricool 2026:** Instagram carousels get about 4.7x the views and 5.8x the interactions of TikTok carousels. — [Metricool](https://metricool.com/press-release-instagram-study-2026/)
- **[OFFICIAL via press, OLDER 2024]:** TikTok told creators that carousels get "2.9x more comments, 1.9x more likes, 2.6x more shares" than video, and was pushing brands toward photo posts. — [Modern Retail](https://www.modernretail.co/technology/tiktok-is-pushing-brands-to-post-photos-instead-of-videos/)
- **[GUIDE] Format specs:**
  - Up to **35 photos** per post. The minimum is cited as 2 or 4 depending on the source.
  - Images are 1080x1920 (9:16).
  - Music can be added; TikTok may auto-add a trending sound, and one guide says carousel music can't be removed.
  - TikTok may default to a video-style auto-advancing slideshow unless the creator switches back to Photo Mode. Auto-advance is about 3 s per slide.
  - SocialRails suggests 5–10 slides for completion, which is a vendor opinion. — [Metricool TikTok slideshow guide](https://metricool.com/tiktok-slideshow/); [SocialRails](https://socialrails.com/sizes/tiktok/carousel); [Buffer TikTok carousel](https://buffer.com/resources/tiktok-carousel/); [Kapwing](https://kapwing.com/resources/how-to-post-photos-and-carousels-on-tiktok-with-photo-mode)

### Inferences
- Render a 9:16 variant with bigger type, the same 7–10 slides, and a trending or neutral sound.
- Make sure the post publishes as Photo Mode (swipeable), not as a slideshow video.
- The share deficit (Fanpage Karma) means TikTok carousels are poor for virality. Use them for saves and engagement from existing followers.

### Gaps
- No official TikTok 2025–26 newsroom data on photo mode reach was found.
- Whether the TikTok Content Posting API supports photo mode with music selection was not verified here.

---

## 6. Caption length, hashtags, keyword captions

### Takeaway
Instagram limited posts and reels to **5 hashtags**, rolling out from about December 19, 2025 after a year of tests, some of which used a limit of 3. Instagram advises specific, relevant tags rather than generic ones like #reels or #explore. No 2025–26 study on caption length for carousels was found.

### Cited Findings
- **[OFFICIAL via press] 5-hashtag cap.**
  - Instagram is gradually limiting captions on posts and reels to 5 hashtags, down from 30, with rollout reported from about December 19, 2025.
  - The guidance: avoid generic tags like #reels and #explore, which don't help Explore placement and may hurt performance.
  - Some outlets reported it as a test; Social Media Today notes earlier tests limited many users to 3. — [Social Media Today](https://www.socialmediatoday.com/news/instagram-implements-new-limits-on-hashtag-use/808309/); [BetaNews, Dec 19 2025](https://betanews.com/2025/12/19/instagram-puts-a-limit-on-hashtag-usage/); [Business Today](https://www.businesstoday.in/technology/news/story/no-more-hashtag-stuffing-instagram-limits-hashtag-usage-to-just-5-per-reel-and-post-507444-2025-12-19); [NewsX (calls it a test)](https://www.newsx.com/tech-and-auto/big-instagram-change-restriction-on-hashtag-usage-announced-here-is-what-you-need-to-know-131444)
- **[GUIDE]** Use 3–5 specific tags that describe the content. — [PostEverywhere](https://posteverywhere.ai/blog/instagram-carousel-best-practices)

### Inferences
- Hard-cap the caption generator at 5 hashtags, ideally 3–5 niche ones (e.g. #AInews #LLM #OpenAI). Any more may be rejected or truncated.
- Put keyword-rich plain-language terms (model names, company names, "AI tools") in the first caption line for search.
- Include sources and links in the caption, and a sends-oriented CTA.

### Gaps
- No 2025–26 data on optimal caption length for carousels was found.
- No primary Instagram source on keyword or SEO captions was fetched in this pass. Mosseri has discussed keywords previously, but this was not verified here.
- Behaviour of the hashtag cap via the Graph API (rejection vs truncation) is unknown.
