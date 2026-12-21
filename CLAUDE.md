# Story video: context for working on this repo

## What this is
A service that turns 10 to 30 photos into a short, emotional story video (about 25 to 75 seconds, vertical 720x1280). Target: Israeli families, occasion-driven (trips, birthdays, bar/bat mitzvah, weddings, memorials). Lean and mostly automated, with an accessible price.

## Current state: happy path only
- `app/storyboard.py`: the contract between planning and rendering. Per shot: photo, seconds, motion, transition into the next shot, caption; plus title and mood. Today rules fill it (`default_storyboard`); next the page edits it, then an AI proposes it. `parse_storyboard` clamps bad values instead of failing, so a sloppy AI proposal still renders.
- `app/render.py` executes a storyboard and decides nothing. One ffmpeg run per shot (zoompan, optional caption overlay, transition into the next shot), then concat. Peak memory is about 260 MB. Keep it that way:
  - A single graph with every photo needs about 2.6 GB. Do not go back to that.
  - The next shot inside a segment is trimmed to the transition length, or ffmpeg queues frames it never uses.
  - Captions are a single-frame PNG input with `eof_action=repeat`. A looped caption input runs ahead of zoompan and costs about 150 MB more.
- Claude storyboard (`app/ai_storyboard.py`): when `ANTHROPIC_API_KEY` is set, Claude gets the customer's description, title, and 512px previews with date taken, and returns storyboard JSON. It runs in the background before rendering. Any failure falls back to the rules board. Model from `AI_MODEL` (default `claude-haiku-5-5`). Backup keys `ANTHROPIC_API_KEY_1` to `_9`, tried in order: no credit, 401 or 403 moves to the next key and benches the failed one for an hour; 429 and 5xx move on without benching. Only key names appear in reports, never values. Each call's cost is computed from the usage block and `PRICES` (override with `AI_PRICE_IN`/`AI_PRICE_OUT`) and shown in the debug panel. The customer's own title and a hand-made order always win. Order is hybrid (`_hybrid_order`, enforced in code, not only in the prompt): date-taken order, except Claude may pick one opening and one closing photo. The prompt forbids inventing places; keep it that way.
- Opening and closing: the title is drawn over the first photo (no black title card) and `storyboard.closing` over the last one, on a soft band in the lower third; those shots get at least 3.5 s and 4 s. Claude writes the closing line and picks both photos with that in mind.
- Animation (`app/animate.py`): when `FAL_KEY` is set and the customer ticks the consent box, Claude marks up to `AI_ANIMATE_MAX` (default 2) shots with `animate` and an English motion `prompt`; the cap and a 3.5 to 4.5 s shot length are enforced in code. Each marked shot's prepared 9:16 still goes to fal's queue API (`FAL_MODEL`, default `minimax/h3-max-turbo/image-to-video`) as a data URI, in parallel; 5 s clips come back and replace the zoom for that shot (scaled to 720x1280, last frame held if short; `fps`+`settb` after trim or xfade refuses the input). Keys `FAL_KEY`, `FAL_KEY_1` to `_9` with the same failover as Anthropic. A failed clip falls back to the zoom; a render that fails with clips is redone without them. No consent, no upload. Peak memory with clips about 310 MB.
- Continuous mode (`mode=continuous`, `render_continuous`): one unbroken take like the growth videos. Every shot is a fal clip from its photo to the NEXT photo (`end_image_url`, first-last frame); the last clip has no end frame. Clips are joined without transitions of our own; title over the first piece, closing over the last, captions on the rest. A failed clip becomes a zoom that dissolves into the next photo, so the join holds. Needs consent; trial cap `CONTINUOUS_MAX_PHOTOS` (default 6). Claude gets a mode note and writes one prompt per pair; `_all_animated` fills any missing prompt. Joins: each piece dissolves for `JOIN_SECONDS` (0.3 s) into the first frames of the next clip, because a model ends near the next photo, not on it. The colour look is applied once in the final pass, in the same filter_complex as the music (a `-vf` beside `-filter_complex` with `-shortest` buffered the whole video: 530 MB). Clip inputs decode with `-threads 2`. Peak memory about 280 MB per step.
- Motion: Ken Burns zooms travel 18% (`ZOOM`) with smoothstep easing; pans at 1.15. The nostalgic look adds a vignette and moving film grain. Animation prompts ask for clear, noticeable motion: the first family test found gentle motion too still.
- Photo order: by EXIF date taken (`photo_meta.chronological_order`) unless the customer reordered by hand.
- Orientation: `storyboard.orientation` is portrait (720x1280) or landscape (1280x720), the customer's choice, never Claude's. `render.set_canvas` sets W and H per job; safe only because renders run one at a time. Photos are prepared at 1.5x (`WORK_SCALE`), which keeps every step under about 280 MB in both shapes.
- Share: on phones the page hands the MP4 itself to the system share sheet (WhatsApp, mail); otherwise it offers a WhatsApp or mail link to the download URL, which lives only as long as the dyno's /tmp.
- Continuous clips are `CONTINUOUS_CLIP_SECONDS` long (default 3; Kling stays at 5). With 5 s clips the model animated one photo and jumped to the next at the end, which the first family run saw as cuts. Prompts have two halves: the motion, then what it becomes, naming the next photo. Each clip's last frame is compared with the photo it should land on (`end_match`, 0 to 100, shown in the debug panel; under 75 is flagged as a jump; threshold not yet calibrated on real photos).
- `FAL_RESOLUTION` (480P, 768P, 1080P; default 768P) sets the MiniMax clip resolution.
- Version: `app/version.py` (VERSION and a short NOTE). Bump it on every push; the page footer shows it, and in debug mode also the AI model and the key config var names found.
- Debug panel: Heroku config var `SHOW_DEBUG=true` shows a collapsible technical panel (EXIF per photo via `app/photo_meta.py`: date taken, GPS, camera, editing software; summary; render time). Unset it to hide. GPS is personal data: show it only in this panel, never log it.
- Music: an optional upload from the page, else `app/assets/music.mp3` if present. Trimmed to the video and faded out.
- Two stages: `POST /api/jobs` writes the script (Claude may already mark shots and write prompts; nothing goes to fal) and renders a free preview with zooms in place of clips (continuous: zooms dissolving photo to photo). The page shows the script for editing (title, closing, captions, motion, order, which shots to animate, prompts) as a compact list: one row per photo, tap to open it, one open at a time. `POST /api/jobs/{id}/render` renders the edited script: again as a preview, or with `animate_now=yes` plus consent as the final video. Photos stay on the dyno between stages (up to 24 h or a restart) and are deleted after the final render.
- Photo advice: the page checks each photo in the browser as it is picked, no AI and no upload (short side under 700 px, mean brightness under 45, Laplacian variance under 25 on a 512 px copy; first-guess thresholds) and marks it. Claude adds `shot.note`, short Hebrew advice only for photos that will hurt the video (hidden or tiny faces, big groups, screenshots, near-duplicates); both show on the photo's row in the script editor.
- Page: three steps (photos, story, script and video), two columns on wide screens. `/demo.mp4` serves `app/static/demo.mp4` as a sample result on the start page if the file exists (photos without faces).
- `app/main.py`: FastAPI. Upload, background thread render, polling, download. Job state lives in memory and files in `/tmp`, so both are lost when the dyno restarts.
- ffmpeg comes from `imageio-ffmpeg`, so no buildpack is needed. Hebrew titles go through `python-bidi` with Pillow's BASIC layout. Do not let raqm reorder them a second time.
- Heroku cuts requests at 30 s, so anything long runs in the background.
- The Procfile pins `--workers 1`: Heroku sets WEB_CONCURRENCY, uvicorn honours it, and in-memory job state then breaks across processes. Keep it at 1 until job state moves to Upstash.

## Decided so far
- Pricing (draft): 10 photos 49 ILS (motion only, no AI), 20 photos 99 ILS (AI on 2 to 3 key photos), 30 photos 129 ILS. Human review is an optional add-on.
- Fixes go through a closed menu (transition, music, photo order), not free text. Regenerating an AI clip is limited.
- Delivery goes back to the channel the order came from: email (Resend, as in gambacloud/salesforce-debugtool `app.py`) or Telegram.
- The pipeline is fixed rules, not an agent. The AI is used inside steps only: script, difficulty score per transition, face-drift check.

## Next steps, in order
1. Done: live on Heroku (app `make-seret`, auto-deploys from `main`). Done: storyboard renderer, music upload, mood grade.
1b. Done: Claude proposes the storyboard. Next: tune the prompt on the first real case (a roots trip: mother and two sons), then a storyboard screen in the page to review and edit Claude's proposal before rendering.
2. Job state and queue in Upstash Redis (REST; see `share.py` and `ratelimit.py` in gambacloud/sfdc-flow-tool). Files go to R2 or S3.
3. A worker that can run on a local machine and pull jobs from Upstash (hybrid mode).
4. Done (v0.12): AI animation through fal. Done (v0.13): continuous mode, trial up to 6 photos. Next: compare H3 Max Turbo ($0.04/s) with Kling O3 Pro ($0.11/s) on the same photos; later route by difficulty.
5. Payment link (Morning or Grow), and a Telegram bot as a second entry point (polling, files sent as documents so EXIF survives).

## Backlog (noted, not started; from looking at GrowingTale)
- Two products: "growth" (continuous, same person over time) and "memories" (every photo animated with strong motion, ordinary edit transitions between them). A trip is memories, not continuous: unrelated places give the model nothing to bridge.
- Animation share is the price lever: fal bills per generated second (H3 Max Turbo about $0.04/s), so 20 photos x 3 s is about $2.40, the worst case. Tiers: motion only, part animated, all animated.
- Google sign-in, then one free video of 4 to 5 photos including editing, one per account.
- Budget per order as worst case = full render + one full re-render. Cache clips by (photo, prompt, end photo, model, seconds) so an edit regenerates only the clips that changed (today every final render regenerates all of them).

## Competitors to keep in mind
Glim (glim.co.il, Israeli, 99 to 449 ILS by length, covers events too), GrowingTale (growingtale.com, $24.90 to $124.90), Apple and Google Photos (free memory videos).
