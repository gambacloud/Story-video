# Story video: context for working on this repo

## What this is
A service that turns 10 to 30 photos into a short, emotional story video (about 25 to 75 seconds, vertical 720x1280). Target: Israeli families, occasion-driven (trips, birthdays, bar/bat mitzvah, weddings, memorials). Lean and mostly automated, with an accessible price.

## Current state: happy path only
- `app/render.py`: one ffmpeg run per photo (zoompan + crossfade into the next photo), then concat. Peak memory is about 260 MB. A single graph with every photo needs about 2.6 GB, so do not go back to that.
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
1. Live on Heroku as is.
2. Job state and queue in Upstash Redis (REST; see `share.py` and `ratelimit.py` in gambacloud/sfdc-flow-tool). Files go to R2 or S3.
3. A worker that can run on a local machine and pull jobs from Upstash (hybrid mode).
4. AI touch through fal (Wan about $0.05/s, Kling 2.5 Turbo Pro about $0.07/s; Veo only for hard transitions), with routing by difficulty.
5. Payment link (Morning or Grow), and a Telegram bot as a second entry point (polling, files sent as documents so EXIF survives).

## Competitors to keep in mind
Glim (glim.co.il, Israeli, 99 to 449 ILS by length, covers events too), GrowingTale (growingtale.com, $24.90 to $124.90), Apple and Google Photos (free memory videos).
