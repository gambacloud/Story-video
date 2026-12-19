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

## Music

Put a track you have the rights to at `app/assets/music.mp3`. It will be trimmed to the video's length and faded out. Without the file, the video is silent.

## Not yet

AI touch on key photos (fal), storage on S3/R2, a queue and a separate worker, payment, email delivery.
