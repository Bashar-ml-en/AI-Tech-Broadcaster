# Era of AI reel renderer v2 (Remotion)

A free, local alternative to the v1 reel engine (`src/video_synthesizer.py`, ffmpeg + PIL).
v1 stays the default and the fallback; v2 is opt-in and A/B testable.

- 1080x1920, 30 fps, 20–45 s (narration length + 1.2 s, padded to 20 s; narration over 45 s falls back to v1)
- Templates (`src/scenes/`): hook title (first 1.5 s), official source image pan, how-it-works code/diagram card,
  stat card, CTA end card with `@Eraof_Ai`. Burned-in captions timed to the narration (`src/Captions.tsx`).
- Brand: ink `#0A0C16`, teal `#2DE2C8`, violet `#8B5CF6`, pink `#EC4899`, white text.
  Fonts: Avenir Next Heavy/Demi (macOS system font), Inter 800/600 bundled via `@fontsource/inter` (SIL OFL) as fallback.
- The "AI-generated video · facts from the official source" label is always on screen.

## Grounding rules (do not break)

- Every number on screen is copied verbatim from the brief by `src/video_engine_v2.py` (`build_reel_props`).
  The templates never compute, round, convert or animate numbers (no count-up: it would draw in-between values).
- The stat card is only scheduled when the brief itself contains figures with a unit or a large count;
  version numbers ("Gemini 3.8") and years are not treated as stats.
- `render_reel_v2` re-checks the props (`ungrounded_numbers`) and refuses to render if any digit run is not in the brief.
- Diagram steps are lettered A/B/C, not numbered, so no extra digits appear.

## How it is driven

`src/video_engine_v2.py`:

- `render_reel_v2(brief, audio_path, out_path) -> Optional[str]` writes `props.json`, copies narration (and the
  official hero image from `src/source_visuals.py`, if any) into a temporary public dir and runs
  `npx --no remotion render src/index.ts ReelV2 <out> --props=... --public-dir=...` in its own process group with a
  timeout (`VIDEO_V2_TIMEOUT_S`, default 600). Any failure returns `None`.
- `synthesize_reel_v2(brief, name)` narrates with the same TTS path and script as v1, then renders.
- `VIDEO_ENGINE=v1|v2|ab` (default `v1`) selects the engine in the reel branch of `src/pipeline.py`. `ab` Thompson-samples
  the arm through `src/experiments.py` (uniform until there is outcome data). The engine actually used is written to
  `brief["video_engine"]` and recorded as experiment dimension `video_engine`.

## Setup and local use

```bash
cd video/remotion
npm ci                       # Node 18+; installs Remotion and the bundled font
npx remotion browser ensure  # one-time download of Chrome Headless Shell
npm run studio               # preview with fixtures/sample-props.json
npx tsc --noEmit             # typecheck
```

`fixtures/sample-brief.json` is a made-up announcement from a fictional lab, for local renders and tests only.
## Render speed

A 29 s reel renders in about 65 s on this 4-core Intel Mac (110 s before tuning). What made the difference:

- `--gl=angle` (GPU compositing); set `VIDEO_V2_GL=default` to leave Remotion's choice, e.g. on a headless Linux box.
- The background glows and grid move with `transform` only, so they are composited instead of repainted each frame.
- The source card's blurred background is made once in Python (`_make_backdrop`) instead of a CSS `blur()` per frame.

Things that did not help here: more than 4 Chrome tabs (`--concurrency`), a faster x264 preset (encoding is not the
bottleneck), and lower JPEG quality. About 10 s of each render is fixed start-up (webpack bundle from cache, Chrome launch).

## Licence (checked 2026-12-04, `node_modules/remotion/LICENSE.md`, Remotion 4.0.548)

Remotion is source-available, not MIT. The **Free License** covers: individuals, for-profit organisations with
**up to 3 employees**, non-profits, and evaluation. It allows commercial use for creating videos. It does not allow
selling or relicensing a derivative of Remotion itself. A for-profit organisation with more than 3 employees needs a
paid **Company License** (https://www.remotion.dev/docs/license/pricing). The licence notes that terms change slightly in
Remotion 5.0, so re-check before upgrading past 4.x. Era of AI qualifies for the free licence while it stays an
individual or a company of 3 people or fewer.
