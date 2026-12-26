"""A short burst of warm sparkles laid over the seams of continuous mode.

Why: a reference video (made by another bot) hid the moment a face changes under gold particles. The eye
follows the sparkles and misses the swap. This is a test setting (CONTINUOUS_SPARKLE), off by default:
on a memorial video sparkles can look cheap.

How: Python writes one light-on-black "sparkle track" as long as the film (black except around each seam,
where the burst rises for RISE s and fades for FALL s), and the final pass lays it over the film with a
screen blend on brightness only (colour stays the film's). Overlaying transparent PNG sequences inside each piece was tried first and cost 100 to 190 MB
more per step (ffmpeg queued frames while the slower input caught up); a second file read at the same pace
as the film costs almost nothing.
"""
from __future__ import annotations

import math
import os
import random
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

RISE = 0.5   # seconds before the seam
FALL = 0.6   # seconds after it
COUNT = 110


def enabled() -> bool:
    return os.environ.get("CONTINUOUS_SPARKLE", "off").strip() == "on"


def _sprite(size: int) -> Image.Image:
    """A soft warm dot with a tiny bright core and a four-point glint."""
    s = size * 4
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c = s // 2
    d.ellipse((c - size, c - size, c + size, c + size), fill=(255, 205, 120, 200))
    img = img.filter(ImageFilter.GaussianBlur(size * 0.7))
    d = ImageDraw.Draw(img)
    r = max(1, size // 3)
    d.ellipse((c - r, c - r, c + r, c + r), fill=(255, 250, 230, 255))
    if size >= 4:  # glint
        d.line((c - size * 1.6, c, c + size * 1.6, c), fill=(255, 240, 200, 170), width=1)
        d.line((c, c - size * 1.6, c, c + size * 1.6), fill=(255, 240, 200, 170), width=1)
    return img


def _burst(width: int, height: int, fps: int):
    """The burst's frames as RGB on black, rise then fall, drawn one at a time (kept, 33 frames would be 90 MB)."""
    n_rise, n_fall = round(RISE * fps), round(FALL * fps)
    rnd = random.Random(7)  # same burst every time: a look, not noise
    sprites = {s: _sprite(max(2, round(s * min(width, height) / 720))) for s in (4, 6, 9, 13)}
    scale = min(width, height) / 720
    parts = []
    for _ in range(COUNT):
        # Mostly around the middle band, where faces usually are; a few anywhere.
        parts.append({"x": rnd.gauss(0.5, 0.22) * width, "y": rnd.gauss(0.42, 0.22) * height,
                      "size": rnd.choice((4, 4, 4, 6, 6, 9, 13)),
                      "born": rnd.uniform(0, 0.7),                    # share of the rise when it appears
                      "dx": rnd.uniform(-25, 25) * scale, "dy": rnd.uniform(-70, -15) * scale,  # px per second, upward
                      "tw": rnd.uniform(5, 11), "ph": rnd.uniform(0, 6.3)})
    for k in range(n_rise + n_fall):
        t = k / fps
        p = k / max(1, n_rise)
        envelope = min(1.0, p) if k < n_rise else max(0.0, 1 - (k - n_rise + 1) / n_fall) ** 1.5
        img = Image.new("RGBA", (width, height), (0, 0, 0, 255))
        for q in parts:
            if p < q["born"]:
                continue
            alpha = envelope * (0.55 + 0.45 * math.sin(q["tw"] * t + q["ph"]))
            if alpha < 0.05:
                continue
            spr = sprites[q["size"]]
            if alpha < 0.98:
                spr = spr.copy()
                spr.putalpha(spr.getchannel("A").point(lambda a, f=alpha: int(a * f)))
            x = int(q["x"] + q["dx"] * t) - spr.width // 2
            y = int(q["y"] + q["dy"] * t) - spr.height // 2
            img.alpha_composite(spr, (max(0, min(width - spr.width, x)), max(0, min(height - spr.height, y))))
        yield img.convert("RGB").tobytes()


def track(seams: list[float], total: float, width: int, height: int, fps: int, ffmpeg: str, out: Path) -> Path:
    """Write the sparkle track: black, with a burst peaking at each seam time (seconds into the film)."""
    n_rise = round(RISE * fps)
    starts = {round(s * fps) - n_rise for s in seams}
    black = bytes(width * height * 3)
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{width}x{height}", "-r", str(fps), "-i", "-",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-threads", "2", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        burst = iter(())
        for f in range(int(round(total * fps))):
            if f in starts:
                burst = _burst(width, height, fps)
            proc.stdin.write(next(burst, black))
        proc.stdin.close()
    finally:
        if proc.wait(timeout=300):
            raise RuntimeError("sparkle track failed")
    return out
