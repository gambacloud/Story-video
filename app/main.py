"""Happy path web app: upload photos -> background render -> watch / download."""
from __future__ import annotations

import shutil
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

from .render import render

JOBS_DIR = Path("/tmp/story-jobs")   # Heroku's disk is wiped on restart: fine for a demo
MAX_PHOTOS = 30
MAX_PHOTO_MB = 15
KEEP_HOURS = 24
ALLOWED = {".jpg", ".jpeg", ".png", ".webp"}

app = FastAPI(title="Story video")
jobs: dict[str, dict] = {}
render_slot = threading.Semaphore(1)  # one render at a time keeps a small dyno alive


def _cleanup() -> None:
    cutoff = time.time() - KEEP_HOURS * 3600
    for jid, job in list(jobs.items()):
        if job["created"] < cutoff:
            shutil.rmtree(JOBS_DIR / jid, ignore_errors=True)
            jobs.pop(jid, None)


def _run(jid: str, photos: list[Path], title: str) -> None:
    job = jobs[jid]
    job["status"] = "queued"
    job["message"] = "ממתין בתור"
    with render_slot:
        job["status"] = "running"
        try:
            def progress(msg: str) -> None:
                job["message"] = msg
            render(photos, JOBS_DIR / jid / "story.mp4", title=title, progress=progress)
            job["status"] = "done"
            job["message"] = "מוכן"
        except Exception as exc:  # surface the failure to the page instead of hanging
            job["status"] = "error"
            job["message"] = "משהו נכשל בהרכבת הסרטון"
            job["error"] = str(exc)[-500:]
        finally:
            shutil.rmtree(JOBS_DIR / jid / "frames", ignore_errors=True)


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")


@app.post("/api/jobs")
async def create_job(photos: list[UploadFile] = File(...), title: str = Form("")) -> dict:
    _cleanup()
    if not 1 <= len(photos) <= MAX_PHOTOS:
        raise HTTPException(400, f"אפשר להעלות בין 1 ל-{MAX_PHOTOS} תמונות")
    jid = uuid.uuid4().hex[:12]
    folder = JOBS_DIR / jid / "in"
    folder.mkdir(parents=True)
    saved: list[Path] = []
    for i, up in enumerate(photos):  # keep the order the page sent
        ext = Path(up.filename or "").suffix.lower()
        if ext not in ALLOWED:
            raise HTTPException(400, f"סוג קובץ לא נתמך: {up.filename}")
        data = await up.read()
        if len(data) > MAX_PHOTO_MB * 1024 * 1024:
            raise HTTPException(400, f"התמונה {up.filename} גדולה מ-{MAX_PHOTO_MB}MB")
        dst = folder / f"{i:03d}{ext}"
        dst.write_bytes(data)
        saved.append(dst)
    jobs[jid] = {"status": "queued", "message": "ממתין בתור", "created": time.time()}
    threading.Thread(target=_run, args=(jid, saved, title[:60]), daemon=True).start()
    return {"id": jid}


def _video_path(jid: str) -> Path:
    if not jid.isalnum():
        raise HTTPException(404, "לא נמצא")
    return JOBS_DIR / jid / "story.mp4"


@app.get("/api/jobs/{jid}")
def job_status(jid: str) -> dict:
    job = jobs.get(jid)
    if job:
        return {k: v for k, v in job.items() if k != "created"}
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


@app.get("/health")
def health() -> dict:
    return {"ok": True}
