# Story video: context for working on this repo

## What this is
A service that turns 10 to 30 photos into a short, emotional story video (about 25 to 75 seconds, vertical 720x1280). Target: Israeli families, occasion-driven (trips, birthdays, bar/bat mitzvah, weddings, memorials). Lean and mostly automated, with an accessible price.

## Current state: happy path only
- `app/storyboard.py`: the contract between planning and rendering. Per shot: photo, seconds, motion, transition into the next shot, caption; plus title and mood. Today rules fill it (`default_storyboard`); next the page edits it, then an AI proposes it. `parse_storyboard` clamps bad values instead of failing, so a sloppy AI proposal still renders.
- `app/render.py` executes a storyboard and decides nothing. One ffmpeg run per shot (zoompan, optional caption overlay, transition into the next shot), then concat. Peak memory is about 260 MB. Keep it that way:
  - A single graph with every photo needs about 2.6 GB. Do not go back to that.
  - The next shot inside a segment is trimmed to the transition length, or ffmpeg queues frames it never uses.
  - Captions are a single-frame PNG input with `eof_action=repeat`. A looped caption input runs ahead of zoompan and costs about 150 MB more.
- Debug panel: Heroku config var `SHOW_DEBUG=true` shows a collapsible technical panel (EXIF per photo via `app/photo_meta.py`: date taken, GPS, camera, editing software; summary; render time). Unset it to hide. GPS is personal data: show it only in this panel, never log it.
- Music: an optional upload from the page, else `app/assets/music.mp3` if present. Trimmed to the video and faded out.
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
1b. Storyboard screen in the page: per photo, motion, transition and caption menus, before rendering. Then an AI that proposes the storyboard from the photos.
2. Job state and queue in Upstash Redis (REST; see `share.py` and `ratelimit.py` in gambacloud/sfdc-flow-tool). Files go to R2 or S3.
3. A worker that can run on a local machine and pull jobs from Upstash (hybrid mode).
4. AI touch through fal (Wan about $0.05/s, Kling 2.5 Turbo Pro about $0.07/s; Veo only for hard transitions), with routing by difficulty.
5. Payment link (Morning or Grow), and a Telegram bot as a second entry point (polling, files sent as documents so EXIF survives).

## Competitors to keep in mind
Glim (glim.co.il, Israeli, 99 to 449 ILS by length, covers events too), GrowingTale (growingtale.com, $24.90 to $124.90), Apple and Google Photos (free memory videos).
