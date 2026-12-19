# Story video

Happy path: upload up to 30 photos, get a short vertical story video (720×1280) with a gentle zoom on every photo and cross-fades between them. No AI yet.

## Run locally

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000.

## Deploy to Heroku

Live app: `make-seret` on Heroku, auto-deploys on every push to `main`.


1. Create an app: `heroku create story-video` (or in the dashboard).
2. Deploy tab › GitHub › connect this repo › Enable Automatic Deploys.
3. That's it. ffmpeg comes from the `imageio-ffmpeg` package, so no buildpack is needed.

## How it works

- `app/render.py` renders one short segment per photo (the photo plus its fade into the next one) and joins them with ffmpeg's concat. One big ffmpeg graph with every photo needs gigabytes of memory; this way the peak stays around 260 MB, which fits a 512 MB dyno.
- `app/main.py` saves the upload, renders in a background thread (Heroku cuts requests after 30 seconds), and the page polls for status.
- One render at a time. Jobs live in `/tmp` and are deleted after 24 hours, or when the dyno restarts.

## Claude writes the storyboard

Set `ANTHROPIC_API_KEY` as a Heroku config var. The page then shows a "tell us about the video" field, and Claude proposes the order, timing, motion, transitions, captions and title from the description and small previews of the photos. Optional `AI_MODEL` (default `claude-haiku-5-5`). Backup keys: `ANTHROPIC_API_KEY_1` … `ANTHROPIC_API_KEY_9`. When a key is out of credit, revoked or rate-limited, the next one is tried; a dead key is skipped for an hour. Without the key, or if the call fails, the rules-based storyboard is used. Photos are sent to the Anthropic API for this step.

## AI animation

Set `FAL_KEY` (backups `FAL_KEY_1` … `_9`). The page then shows a consent box; when ticked, Claude picks up to `AI_ANIMATE_MAX` photos (default 2) and writes a motion prompt for each, and fal turns them into 5-second clips that replace the zoom. `FAL_MODEL` picks the model (default `minimax/h3-max-turbo/image-to-video`; also `minimax/h3-max/image-to-video`, `fal-ai/kling-video/o3/pro/image-to-video`). `FAL_PRICE_PER_SEC` overrides the price used for the cost shown in the debug panel. If a clip fails, that photo keeps its zoom.

## Continuous mode (trial)

With animation on, the page offers "continuous": every photo becomes a clip that starts on it and ends on the next photo (first-last frame), and the clips are joined into one unbroken take, like a growth video. About $0.20 per photo with H3 Max Turbo. Limited to `CONTINUOUS_MAX_PHOTOS` (default 6) while it's being tried.

## Debug panel

Set the Heroku config var `SHOW_DEBUG=true` (Settings › Reveal Config Vars) to show a collapsible "technical info" panel under each job: EXIF date, GPS and camera per photo, a summary, and render time. Remove the var to hide it. No redeploy needed: changing a config var restarts the dyno.

## Storyboard

Every render executes a storyboard (`app/storyboard.py`). The page sends `title` and `mood` and gets a default one; a client can also post a full `storyboard` JSON:

```json
{"title": "טיול לאיטליה", "mood": "nostalgic",
 "shots": [{"photo": 0, "seconds": 2.5, "motion": "zoom_in", "transition": "slideleft", "caption": "רומא"}]}
```

Motions: zoom_in, zoom_out, pan_left, pan_right, static. Transitions: fade, dissolve, slideleft, slideright, wipeleft, circleopen, zoomin. Moods: neutral, nostalgic, joyful.

## Music

The customer can attach a track on the page (mp3, m4a, wav, ogg, up to 15 MB). Otherwise `app/assets/music.mp3` is used if it exists. The track is trimmed to the video's length and faded out.

## Not yet

AI touch on key photos (fal), storage on S3/R2, a queue and a separate worker, payment, email delivery.
