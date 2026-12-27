"""Happy path web app: upload photos -> background render -> watch / download."""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from . import ai_storyboard, animate, photo_meta
from . import auth, motions, music as music_lib, quota, settings, styles
from .render import render, render_continuous
from .version import NOTE, VERSION
from .storyboard import MOODS, default_storyboard, parse_storyboard

JOBS_DIR = Path("/tmp/story-jobs")   # Heroku's disk is wiped on restart: fine for a demo
MAX_PHOTOS = 30
MAX_PHOTO_MB = 15
KEEP_HOURS = 24
ALLOWED = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}  # HEIC through pillow-heif
AUDIO = {".mp3", ".m4a", ".aac", ".wav", ".ogg"}
MAX_AUDIO_MB = 15

app = FastAPI(title="Story video")
jobs: dict[str, dict] = {}
render_slot = threading.Semaphore(1)  # one render at a time keeps a small dyno alive

# Heroku config var SHOW_DEBUG=true turns on the technical panel; unset it to hide.
DEBUG = os.environ.get("SHOW_DEBUG", "").strip().lower() in ("1", "true", "yes", "on")

# Paths open without signing in: the page itself, its settings, sign-in, health, the sample video, and a finished
# video by its id (the id is a random uuid; a video shared as a link must play for people without an account).
OPEN = ("/", "/api/config", "/api/auth/google", "/api/auth/logout", "/health", "/demo.mp4", "/api/music")


@app.middleware("http")
async def gate(request: Request, call_next):
    """With sign-in on, every other path needs the signed cookie."""
    path = request.url.path
    request.state.email = auth.read_cookie(request.cookies.get(auth.COOKIE))
    if (auth.enabled() and path not in OPEN and not path.endswith("/video") and not path.startswith("/music/")
            and not request.state.email):
        return JSONResponse({"detail": "צריך להתחבר"}, status_code=401)
    return await call_next(request)


def _debug_for(request: Request) -> bool:
    """The debug panel and test settings: only with SHOW_DEBUG, and with sign-in on, only for admins."""
    return DEBUG and auth.is_admin(getattr(request.state, "email", None))


def _cleanup() -> None:
    cutoff = time.time() - KEEP_HOURS * 3600
    for jid, job in list(jobs.items()):
        if job["created"] < cutoff:
            shutil.rmtree(JOBS_DIR / jid, ignore_errors=True)
            jobs.pop(jid, None)


def _render_job(job: dict, jid: str, photos: list[Path], board, music: Path | None,
                progress, with_clips: bool) -> None:
    """Pick the renderer for the job's mode. Whatever the AI parts do, the customer gets a video:
    a render that fails with AI clips is redone without them. Without clips this is the cheap preview:
    the same storyboard with zooms in place of the AI clips (in continuous mode, zooms that dissolve
    from photo to photo)."""
    out = JOBS_DIR / jid / "story.mp4"
    continuous = job["mode"] == "continuous"
    make_clips = None
    if with_clips:
        def make_clips(stills, work):
            clips, clip_reports = animate.animate(board, stills, work, continuous=continuous,
                                                  seconds=animate.moments_seconds() if job["mode"] == "moments" else None)
            if "debug" in job:
                job["debug"]["animation"] = clip_reports
            return clips
    try:
        if continuous:
            render_continuous(photos, out, board, music=music, progress=progress,
                              make_clips=make_clips, clip_seconds=animate.continuous_seconds())
        else:
            styles.renderer(board.style)(photos, out, board, music=music, progress=progress, make_clips=make_clips)
    except Exception:
        if make_clips is None:
            raise
        if "debug" in job:
            job["debug"]["animation_render_failed"] = True
        if continuous:  # the zoom-and-dissolve version keeps the one-take feel
            render_continuous(photos, out, board, music=music, progress=progress,
                              clip_seconds=animate.continuous_seconds())
        else:
            styles.renderer(board.style)(photos, out, board, music=music, progress=progress)


def _run(jid: str, board, ai: dict | None = None, with_clips: bool = False) -> None:
    """Stage 1 (ai given): Claude writes the script, then a cheap preview without AI clips.
    Stage 2 (with_clips): the customer's edited script, rendered with AI clips."""
    job = jobs[jid]
    photos, music = job["photos"], job["music"]
    job.update(status="queued", message="ממתין בתור", rendered=False)
    with render_slot:
        job["status"] = "running"
        started = time.time()
        try:
            if ai:  # Claude proposes the storyboard; rules-based board is the fallback
                job["message"] = "כותבים תסריט לסרטון"
                board, report = ai_storyboard.propose(photos, ai["meta"], board, ai["description"],
                                                      ai["title"], keep_order=ai["keep_order"],
                                                      animate_max=ai["animate_max"],
                                                      continuous=ai["continuous"], moments=ai["moments"],
                                                      lang=ai.get("lang", "he"))
                if "debug" in job:
                    job["debug"]["ai"] = report
                started = time.time()
            job["storyboard"] = board.to_json()
            if "debug" in job:
                job["debug"]["storyboard"] = json.loads(board.to_json())
                job["debug"].pop("animation", None)
            def progress(msg: str) -> None:
                job["message"] = msg
            _render_job(job, jid, photos, board, music, progress, with_clips)
            job["renders"] = job.get("renders", 0) + 1
            job["animated"] = with_clips
            job["status"] = "done"
            job["message"] = "מוכן"
            if "debug" in job:
                job["debug"]["render_seconds"] = round(time.time() - started, 1)
                job["debug"]["video_kb"] = round((JOBS_DIR / jid / "story.mp4").stat().st_size / 1024)
        except Exception as exc:  # surface the failure to the page instead of hanging
            job["status"] = "error"
            job["message"] = "משהו נכשל בהרכבת הסרטון"
            job["error"] = str(exc)[-500:]
        finally:
            shutil.rmtree(JOBS_DIR / jid / "frames", ignore_errors=True)
            if with_clips:  # the final video is made: the photos are not kept after it
                shutil.rmtree(JOBS_DIR / jid / "in", ignore_errors=True)
                job["photos_deleted"] = True


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")


@app.post("/api/jobs")
async def create_job(photos: list[UploadFile] = File(...), title: str = Form(""),
                     mood: str = Form("neutral"), storyboard: str = Form(""),
                     order: str = Form("taken"), description: str = Form(""),
                     consent: str = Form(""), mode: str = Form("motion"),
                     orientation: str = Form("portrait"), style: str = Form("plain"),
                     lang: str = Form("he"), track_id: str = Form("", alias="track"),
                     music: UploadFile | None = File(None)) -> dict:
    _cleanup()
    if not 1 <= len(photos) <= MAX_PHOTOS:
        raise HTTPException(400, f"אפשר להעלות בין 1 ל-{MAX_PHOTOS} תמונות")
    # Validate everything cheap before writing anything to disk.
    if storyboard.strip():
        try:
            board = parse_storyboard(storyboard, len(photos))
        except (ValueError, TypeError):
            raise HTTPException(400, "ה-storyboard לא תקין")
    else:
        board = None  # built after saving, once we can read the dates the photos were taken
    has_music = music is not None and bool(music.filename)
    if has_music and Path(music.filename).suffix.lower() not in AUDIO:
        raise HTTPException(400, f"סוג קובץ מוזיקה לא נתמך: {music.filename}")
    if mode not in ("motion", "moments", "continuous"):
        mode = "motion"
    if mode == "continuous" and len(photos) > animate.continuous_max():
        raise HTTPException(400, f"רצף בשלב הניסיון: עד {animate.continuous_max()} תמונות")
    if mode == "moments" and len(photos) > animate.moments_max():
        raise HTTPException(400, f"רגעים בשלב הניסיון: עד {animate.moments_max()} תמונות")
    for up in photos:
        if Path(up.filename or "").suffix.lower() not in ALLOWED:
            raise HTTPException(400, f"סוג קובץ לא נתמך: {up.filename}")

    jid = uuid.uuid4().hex[:12]
    folder = JOBS_DIR / jid / "in"
    folder.mkdir(parents=True)
    try:
        saved, track = await _save_uploads(photos, music if has_music else None, folder)
    except HTTPException:
        shutil.rmtree(JOBS_DIR / jid, ignore_errors=True)
        raise
    meta = [photo_meta.extract(p, up.filename or "") for p, up in zip(saved, photos)]
    if board is None:
        # Phone galleries hand photos over newest-first or in tap order; tell the
        # story in the order it happened unless the customer arranged it by hand.
        sequence = photo_meta.chronological_order(meta) if order != "manual" else None
        board = default_storyboard(len(saved), title=title,
                                   mood=mood if mood in MOODS else "neutral", order=sequence,
                                   orientation=orientation,
                                   style="plain" if mode == "continuous" else style)
    jobs[jid] = {"status": "queued", "message": "ממתין בתור", "created": time.time(),
                 "storyboard": board.to_json(), "photos": saved,
                 "music": track or music_lib.path(track_id),  # an upload wins over a library track
                 "mode": mode,
                 # Photos without a date taken (WhatsApp copies, screenshots, some edits): the date order can't
                 # place them, so the page asks the customer to check where they landed. Indexes only, no names.
                 "undated": [i for i, m in enumerate(meta) if not m.get("taken")] if order != "manual" else []}
    if DEBUG:  # read before the render deletes the uploads
        jobs[jid]["debug"] = {"mode": mode, "summary": photo_meta.summarize(meta), "photos": meta,
                              "storyboard": json.loads(board.to_json()),
                              "music": music.filename if has_music else None}
    # Stage 1. Claude plans only when it's configured and the customer didn't send a finished storyboard.
    # Claude may already mark the shots to animate and write their prompts: nothing goes to fal yet.
    ai = None
    if ai_storyboard.enabled() and not storyboard.strip():
        can_animate = animate.enabled()
        ai = {"meta": meta, "description": description[:500], "title": title[:60],
              "keep_order": order == "manual", "animate_max": animate.max_clips() if can_animate else 0,
              "continuous": can_animate and mode == "continuous",
              "moments": can_animate and mode == "moments",
              "lang": "en" if lang == "en" else "he"}
    threading.Thread(target=_run, args=(jid, board, ai), daemon=True).start()
    return {"id": jid, "storyboard": board.to_json()}


@app.post("/api/jobs/{jid}/render")
def rerender(jid: str, request: Request, storyboard: str = Form(...), animate_now: str = Form(""),
             consent: str = Form("")) -> dict:
    """Stage 2: render the customer's edited script again. animate_now=yes sends the marked shots to fal,
    which needs the consent box; anything else is another free preview."""
    job = jobs.get(jid)
    if not job:
        raise HTTPException(404, "לא נמצא. אולי השרת אותחל מחדש: צריך להעלות שוב")
    if job.get("photos_deleted") or not all(p.exists() for p in job["photos"]):
        raise HTTPException(409, "התמונות כבר נמחקו מהשרת: צריך להעלות שוב")
    if job["status"] in ("queued", "running"):
        raise HTTPException(409, "הסרטון עוד בעבודה")
    try:
        board = parse_storyboard(storyboard, len(job["photos"]))
    except (ValueError, TypeError):
        raise HTTPException(400, "התסריט לא תקין")
    kept = json.loads(job["storyboard"])  # shape and style were chosen at upload; an edit doesn't change them
    board.orientation = kept.get("orientation", board.orientation)
    board.style = kept.get("style", "plain")
    with_clips = animate_now == "yes"
    if with_clips:
        if not animate.enabled():
            raise HTTPException(400, "הנפשה לא זמינה כרגע")
        if consent != "yes":  # photos go to the animation service only with explicit consent
            raise HTTPException(400, "צריך לסמן את האישור לשליחת התמונות להנפשה")
        email = getattr(request.state, "email", None)
        if email and not auth.is_admin(email) and not quota.take(email):  # the pilot's daily limit
            raise HTTPException(429, f"בשלב הניסיון אפשר {quota.limit()} סרטונים מונפשים ביום. "
                                     "התצוגה המקדימה נשארת בחינם, ומחר אפשר שוב.")
        if job["mode"] == "continuous":
            ai_storyboard._all_animated(board)
        elif job["mode"] == "moments":
            ai_storyboard._all_animated(board, continuous=False)
            ai_storyboard._cap_animation(board, len(board.shots), animate.moments_seconds() - 0.5)
        else:
            ai_storyboard._cap_animation(board, animate.max_clips())
    # What reaches the video model is never the customer's free text: menu choices become prompts in code.
    # Continuous mode keeps Claude's photo-to-photo prompts; only an admin may rewrite them.
    if job["mode"] == "continuous":
        if not auth.is_admin(getattr(request.state, "email", None)):
            first = {sh["photo"]: sh.get("prompt", "") for sh in kept.get("shots", [])}
            for shot in board.shots:
                shot.prompt = first.get(shot.photo, shot.prompt)
    else:
        motions.settle(board, animate.moments_beats() if job["mode"] == "moments" else 1)
    threading.Thread(target=_run, args=(jid, board, None, with_clips), daemon=True).start()
    return {"id": jid}


async def _save_uploads(photos: list[UploadFile], music: UploadFile | None,
                        folder: Path) -> tuple[list[Path], Path | None]:
    saved: list[Path] = []
    for i, up in enumerate(photos):  # keep the order the page sent
        data = await up.read()
        if len(data) > MAX_PHOTO_MB * 1024 * 1024:
            raise HTTPException(400, f"התמונה {up.filename} גדולה מ-{MAX_PHOTO_MB}MB")
        dst = folder / f"{i:03d}{Path(up.filename or '').suffix.lower()}"
        dst.write_bytes(data)
        saved.append(dst)
    track = None
    if music is not None:
        data = await music.read()
        if len(data) > MAX_AUDIO_MB * 1024 * 1024:
            raise HTTPException(400, f"קובץ המוזיקה גדול מ-{MAX_AUDIO_MB}MB")
        track = folder.parent / f"music{Path(music.filename).suffix.lower()}"
        track.write_bytes(data)
    return saved, track


def _video_path(jid: str) -> Path:
    if not jid.isalnum():
        raise HTTPException(404, "לא נמצא")
    return JOBS_DIR / jid / "story.mp4"


@app.get("/api/jobs/{jid}")
def job_status(jid: str, request: Request) -> dict:
    job = jobs.get(jid)
    if job:
        hidden = ("created", "storyboard", "photos", "music") + (() if _debug_for(request) else ("debug", "error"))
        out = {k: v for k, v in job.items() if k not in hidden}
        out["storyboard"] = json.loads(job["storyboard"])
        return out
    if _video_path(jid).exists():  # rendered, even if this process didn't track it
        return {"status": "done", "message": "מוכן"}
    raise HTTPException(404, "לא נמצא. אולי השרת אותחל מחדש")


@app.get("/api/jobs/{jid}/video")
def job_video(jid: str, download: bool = False) -> FileResponse:
    path = _video_path(jid)
    if jobs.get(jid, {}).get("status") not in (None, "done") or not path.exists():
        raise HTTPException(404, "הסרטון עוד לא מוכן")
    return FileResponse(path, media_type="video/mp4",
                        filename="story.mp4" if download else None)


@app.get("/api/config")
def config(request: Request) -> dict:
    debug = _debug_for(request)
    email = getattr(request.state, "email", None)
    info = {"debug": debug, "ai": ai_storyboard.enabled(), "version": VERSION,
            "animate": ai_storyboard.enabled() and animate.enabled(),
            "auth": {"enabled": auth.enabled(), "client_id": auth.client_id() if auth.enabled() else None,
                     "email": email}}
    if email and not auth.is_admin(email):
        info["quota"] = {"limit": quota.limit(), "used": quota.used(email)}
    if debug:
        info["quota_store"] = quota.store()
    if debug:  # names of the key config vars found (never the values), and what's in this build
        info["ai_keys"] = [name for name, _ in ai_storyboard._keys()]
        info["ai_model"] = ai_storyboard.os.environ.get("AI_MODEL", "").strip() or ai_storyboard.DEFAULT_MODEL
        info["note"] = NOTE
        if info["animate"]:
            info["animate_model"] = animate.model()
            info["animate_max"] = animate.max_clips()
    if info["animate"]:
        info["continuous_max"] = animate.continuous_max()
        info["moments_max"] = animate.moments_max()
        # the animation menu's names, for the editor's two buttons (the page translates them like any text)
        info["menu"] = {"actions": {k: [v[0], v[1]] for k, v in motions.ACTIONS.items()},
                        "cameras": {k: [v[0], v[1]] for k, v in motions.CAMERAS.items()}}
        info["animate_max"] = animate.max_clips()
        info["clip_seconds"] = animate.CLIP_SECONDS
        info["moments_seconds"] = animate.moments_seconds()
        info["continuous_seconds"] = animate.continuous_seconds()
        info["price_per_second"] = animate._price(animate.model())
    return info


@app.post("/api/auth/google")
def sign_in(credential: str = Form(...)) -> JSONResponse:
    """Google's button posts its ID token here; a good one becomes a signed cookie."""
    if not auth.enabled():
        raise HTTPException(404, "לא זמין")
    try:
        email = auth.verify_google(credential)
    except ValueError as err:
        raise HTTPException(401, str(err))
    if not auth.allowed(email):
        raise HTTPException(403, "החשבון הזה עוד לא ברשימת המוזמנים")
    res = JSONResponse({"email": email})
    res.set_cookie(auth.COOKIE, auth.make_cookie(email), max_age=auth.MAX_AGE, httponly=True, secure=True,
                   samesite="lax")
    return res


@app.post("/api/auth/logout")
def sign_out() -> JSONResponse:
    res = JSONResponse({"ok": True})
    res.delete_cookie(auth.COOKIE)
    return res


@app.get("/api/settings")
def get_settings(request: Request) -> list[dict]:
    """Test settings, shown in the debug panel only."""
    if not _debug_for(request):
        raise HTTPException(404, "לא זמין")
    return settings.current()


@app.post("/api/settings")
def set_settings(request: Request, name: str = Form(...), value: str = Form("")) -> list[dict]:
    """Change one test setting until the next restart. Closed lists and ranges only (see settings.py)."""
    if not _debug_for(request):
        raise HTTPException(404, "לא זמין")
    try:
        settings.change(name, value)
    except ValueError as err:
        raise HTTPException(400, str(err))
    return settings.current()


@app.get("/api/music")
def music_library() -> list[dict]:
    """The ready tracks the page offers (only those whose file is present)."""
    return [{"id": t["id"], "he": t["he"], "en": t["en"]} for t in music_lib.tracks()]


@app.get("/music/{track_id}")
def music_file(track_id: str) -> FileResponse:
    """A library track, for the page's play button."""
    """A 10 s MP3 sample, about 120 KB, not the whole FLAC loop (3 to 5 MB) the films use."""
    file = music_lib.path(track_id)
    if not file:
        raise HTTPException(404, "לא נמצא")
    sample = file.with_name(f"{track_id}.preview.mp3")
    if sample.exists():
        return FileResponse(sample, media_type="audio/mpeg")
    return FileResponse(file, media_type="audio/flac")


@app.get("/demo.mp4")
def demo() -> FileResponse:
    """A sample result for the start page. Put app/static/demo.mp4 in the repo (photos without faces)."""
    path = Path(__file__).parent / "static" / "demo.mp4"
    if not path.exists():
        raise HTTPException(404, "אין סרטון דוגמה")
    return FileResponse(path, media_type="video/mp4")


@app.get("/health")
def health() -> dict:
    return {"ok": True}
