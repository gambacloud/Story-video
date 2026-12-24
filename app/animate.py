"""Bring chosen photos to life with an image-to-video model on fal.

The storyboard marks which shots to animate and how (shot.animate, shot.prompt).
This module turns each into a short clip; the renderer uses a clip in place of
the zoom for that shot. Any failure leaves that shot on its normal zoom.

Config vars: FAL_KEY, then FAL_KEY_1 ... _9 as backups (off when none is set),
FAL_MODEL (default MiniMax H3 Max Turbo), AI_ANIMATE_MAX (default 2),
FAL_PRICE_PER_SEC to override the price table, CONTINUOUS_MAX_PHOTOS (default 6)
for the continuous mode while it's being tried out.
"""
from __future__ import annotations

import base64
import io
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from PIL import Image

from .storyboard import Storyboard

QUEUE = "https://queue.fal.run"
DEFAULT_MODEL = "minimax/h3-max-turbo/image-to-video"
CLIP_SECONDS = 5
POLL_EVERY, GIVE_UP_AFTER = 4, 420   # seconds; a clip usually takes one to three minutes

# USD per second of output, from fal.ai/pricing (December 2026).
PRICES = {
    "minimax/h3-max-turbo/image-to-video": 0.04,
    "minimax/h3-max/image-to-video": 0.08,
    "fal-ai/kling-video/o3/pro/image-to-video": 0.11,
    "xai/grok-imagine-video/image-to-video": 0.07,
}

KEY_NAMES = ["FAL_KEY"] + [f"FAL_KEY_{n}" for n in range(1, 10)]
BENCH_SECONDS = 3600
_benched: dict[str, float] = {}


def enabled() -> bool:
    return any(os.environ.get(name, "").strip() for name in KEY_NAMES)


def model() -> str:
    return os.environ.get("FAL_MODEL", "").strip() or DEFAULT_MODEL


def max_clips() -> int:
    try:
        return max(0, min(int(os.environ.get("AI_ANIMATE_MAX", "2")), 6))
    except ValueError:
        return 2


def _keys() -> list[tuple[str, str]]:
    now = time.time()
    found = [(name, os.environ.get(name, "").strip()) for name in KEY_NAMES]
    return [(name, key) for name, key in found if key and _benched.get(name, 0) < now]


def _price(model_id: str) -> float | None:
    try:
        return float(os.environ["FAL_PRICE_PER_SEC"])
    except (KeyError, ValueError):
        return PRICES.get(model_id)


def continuous_seconds() -> float:
    """Length of each photo-to-photo clip in continuous mode. Short clips make the change between photos the
    point of the clip, like the reference video (about 2 s a photo); 5 s clips spent most of their time on one
    photo and then jumped. Kling takes only 5 or 10 s, so it keeps 5. Set CONTINUOUS_CLIP_SECONDS to change it."""
    if "kling-video" in model():
        return float(CLIP_SECONDS)
    try:
        return min(max(float(os.environ.get("CONTINUOUS_CLIP_SECONDS", "3")), 2.0), 6.0)
    except ValueError:
        return 3.0


def _likeness(a: Path, b: Path) -> int:
    """How alike two pictures are, 0 to 100, on small greyscale copies. Used to check that a clip really ends on
    the next photo: a model that ignores the end frame shows up here as a low number, and the viewer sees a cut."""
    small = (36, 64)
    x = Image.open(a).convert("L").resize(small)
    y = Image.open(b).convert("L").resize(small)
    diff = sum(abs(p - q) for p, q in zip(x.tobytes(), y.tobytes())) / (small[0] * small[1])
    return max(0, round(100 - diff / 1.28))


def _end_match(clip: Path, end_still: Path, work: Path) -> int | None:
    """Likeness between the clip's last frame and the photo it was asked to end on."""
    try:
        from .render import ffmpeg_exe
        last = work / (clip.stem + "_last.png")
        subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-sseof", "-0.2", "-i", str(clip), "-update", "1",
                        "-frames:v", "1", str(last)], check=True, timeout=60)
        return _likeness(last, end_still)
    except Exception:
        return None


def expansion() -> str:
    """MiniMax rewrites our prompt before animating unless this is "disabled". A rewrite can add actions we didn't ask
    for (hands, gestures). FAL_PROMPT_EXPANSION: disabled (our default since v0.25: the model then animates exactly
    Claude's prompt, rules included; in an A/B run it moved as much and followed the prompt more closely), balanced
    (fal's default) or quality."""
    value = os.environ.get("FAL_PROMPT_EXPANSION", "disabled").strip().lower()
    return value if value in ("disabled", "balanced", "quality") else "disabled"


def resolution() -> str:
    """MiniMax clip resolution: 480P, 768P (default) or 1080P. fal's model page lists no price per resolution, so check the bill before assuming 480P is cheaper."""
    value = os.environ.get("FAL_RESOLUTION", "768P").strip().upper()
    return value if value in ("480P", "768P", "1080P") else "768P"


def moments_seconds() -> float:
    """Clip length in moments mode (MOMENTS_CLIP_SECONDS, 4 to 8, default 5). Kling takes only 5 or 10 s."""
    if "kling-video" in model():
        return float(CLIP_SECONDS)
    try:
        return min(max(float(os.environ.get("MOMENTS_CLIP_SECONDS", "5")), 4.0), 8.0)
    except ValueError:
        return float(CLIP_SECONDS)


def moments_beats() -> int:
    """MOMENTS_BEATS: 1 = one big action per photo (default); 2 = an action, then a reaction, in sequence.
    An experiment: the first family runs found single-action clips a little thin."""
    return 2 if os.environ.get("MOMENTS_BEATS", "1").strip() == "2" else 1


def moments_max() -> int:
    """Trial cap on photos in moments mode (every photo becomes a 5 s clip). MOMENTS_MAX_PHOTOS, default 10."""
    try:
        return max(1, int(os.environ.get("MOMENTS_MAX_PHOTOS", "10")))
    except ValueError:
        return 10


def continuous_max() -> int:
    try:
        return max(2, min(int(os.environ.get("CONTINUOUS_MAX_PHOTOS", "6")), 30))
    except ValueError:
        return 6


def _inputs(model_id: str, prompt: str, image: str, end: str | None = None, seconds: float = CLIP_SECONDS) -> dict:
    """Each model family names its fields a little differently. `end` = last frame (first-last frame mode)."""
    if model_id.startswith("minimax/"):
        body = {"prompt": prompt, "image_url": image, "duration": seconds,
                "resolution": resolution(), "prompt_expansion_mode": expansion()}
    elif "kling-video" in model_id:
        body = {"prompt": prompt, "image_url": image, "duration": str(CLIP_SECONDS), "generate_audio": False}
    else:
        body = {"prompt": prompt, "image_url": image, "duration": seconds}
    if end:
        body["end_image_url"] = end
    return body


def _data_uri(still: Path) -> str:
    """The prepared still, at output size, so the clip comes back in the video's aspect ratio."""
    img = Image.open(still).convert("RGB")
    img.thumbnail((1280, 1280))  # keeps 9:16 or 16:9, so the clip comes back in the video's shape
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def _submit(model_id: str, body: dict, report: dict) -> tuple[dict, str]:
    """Submit with key failover. Returns (submit response, key)."""
    failed: list[str] = []
    for name, key in _keys():
        r = httpx.post(f"{QUEUE}/{model_id}", json=body, timeout=60,
                       headers={"Authorization": f"Key {key}", "Content-Type": "application/json"})
        if r.status_code in (200, 201, 202):
            report["key"] = name
            if failed:
                report["failed_keys"] = failed
            return r.json(), key
        failed.append(f"{name}: {r.status_code}")
        if r.status_code in (401, 402, 403):          # bad key or no balance: skip it for a while
            _benched[name] = time.time() + BENCH_SECONDS
        elif r.status_code not in (429, 500, 502, 503, 504):
            break                                      # the request itself is wrong
    report["failed_keys"] = failed
    raise RuntimeError("no fal key accepted the request: " + ", ".join(failed) if failed else "no fal key")


def _one(still: Path, prompt: str, out: Path, model_id: str, end_still: Path | None = None,
         seconds: float = CLIP_SECONDS) -> dict:
    report: dict = {"prompt": prompt, "to_next": end_still is not None}
    started = time.time()
    try:
        end = _data_uri(end_still) if end_still else None
        job, key = _submit(model_id, _inputs(model_id, prompt, _data_uri(still), end, seconds), report)
        auth = {"Authorization": f"Key {key}"}
        while True:
            if time.time() - started > GIVE_UP_AFTER:
                raise TimeoutError(f"no clip after {GIVE_UP_AFTER} s")
            status = httpx.get(job["status_url"], headers=auth, timeout=30).json()
            if status.get("status") == "COMPLETED":
                if status.get("error"):
                    raise RuntimeError(f"{status.get('error_type', 'error')}: {str(status['error'])[:200]}")
                break
            time.sleep(POLL_EVERY)
        result = httpx.get(job["response_url"], headers=auth, timeout=60).json()
        url = (result.get("video") or {}).get("url")
        if result.get("expanded_prompt"):  # what MiniMax actually animated after rewriting our prompt
            report["expanded_prompt"] = str(result["expanded_prompt"])[:2500]
        if not url:
            raise RuntimeError("no video in the result")
        video = httpx.get(url, timeout=120, follow_redirects=True)
        video.raise_for_status()
        out.write_bytes(video.content)
        price = _price(model_id)
        report.update(ok=True, cost_usd=round(price * seconds, 3) if price is not None else None,
                      clip_seconds=seconds)
        if end_still:
            report["end_match"] = _end_match(out, end_still, out.parent)
    except Exception as exc:  # this shot falls back to its zoom
        report.update(ok=False, error=f"{type(exc).__name__}: {str(exc)[:300]}")
    report["seconds"] = round(time.time() - started, 1)
    return report


def animate(board: Storyboard, stills: dict[int, Path], work: Path,
            continuous: bool = False, seconds: float | None = None) -> tuple[dict[int, Path], list[dict]]:
    """Animate the marked shots in parallel. stills: shot position -> prepared 9:16 still.
    continuous: each clip ends on the next shot's photo (first-last frame), so clips join seamlessly.
    Returns (shot position -> clip path for the ones that worked, a report per clip)."""
    model_id = model()
    wanted = [(i, shot) for i, shot in enumerate(board.shots) if shot.animate and i in stills]
    if not wanted:
        return {}, []
    seconds = seconds or (continuous_seconds() if continuous else CLIP_SECONDS)
    with ThreadPoolExecutor(max_workers=min(len(wanted), 8)) as pool:
        futures = {i: pool.submit(_one, stills[i], shot.prompt, work / f"clip_{i:03d}.mp4", model_id,
                                  stills.get(i + 1) if continuous else None, seconds)
                   for i, shot in wanted}
    clips: dict[int, Path] = {}
    reports: list[dict] = []
    for i, shot in wanted:
        rep = futures[i].result()
        rep.update(photo=shot.photo, model=model_id)
        reports.append(rep)
        if rep.get("ok"):
            clips[i] = work / f"clip_{i:03d}.mp4"
    return clips, reports
