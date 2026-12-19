"""Turn an ordered list of photos into a short vertical story video.

Happy path only: gentle zoom/pan on every photo, cross-fades between them,
an optional title card, and an optional background track. No AI yet.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Callable

from bidi.algorithm import get_display
from PIL import Image, ImageFilter, ImageFont, ImageDraw, ImageOps

W, H = 720, 1280          # output size (9:16, fits WhatsApp / stories)
FPS = 30
SECONDS_PER_PHOTO = 2.5   # what the viewer sees per photo
FADE = 0.5                # cross-fade length, overlaps neighbouring photos
WORK_SCALE = 2            # photos are prepared at 2x so the zoom stays sharp

ASSETS = Path(__file__).parent / "assets"
FONT = ASSETS / "DejaVuSans-Bold.ttf"
MUSIC = ASSETS / "music.mp3"   # drop a licensed track here to enable sound


def ffmpeg_exe() -> str:
    exe = os.environ.get("FFMPEG_BINARY")
    if exe:
        return exe
    import imageio_ffmpeg  # ships a static ffmpeg build, works on Heroku as-is
    return imageio_ffmpeg.get_ffmpeg_exe()


def _cover(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    return ImageOps.fit(img, size, Image.LANCZOS)


def prepare_photo(src: Path, dst: Path) -> None:
    """Fit any photo into the 9:16 frame: blurred fill behind, whole photo in front."""
    cw, ch = W * WORK_SCALE, H * WORK_SCALE
    img = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
    bg = _cover(img, (cw // 8, ch // 8)).filter(ImageFilter.GaussianBlur(6)).resize((cw, ch))
    bg = Image.blend(bg, Image.new("RGB", (cw, ch), (0, 0, 0)), 0.35)
    fg = img.copy()
    fg.thumbnail((cw, ch), Image.LANCZOS)
    bg.paste(fg, ((cw - fg.width) // 2, (ch - fg.height) // 2))
    bg.save(dst, quality=90)


def title_card(text: str, dst: Path) -> None:
    cw, ch = W * WORK_SCALE, H * WORK_SCALE
    img = Image.new("RGB", (cw, ch), (18, 18, 20))
    draw = ImageDraw.Draw(img)
    size = 120
    font = ImageFont.truetype(str(FONT), size, layout_engine=ImageFont.Layout.BASIC)
    words, lines, line = text.split(), [], ""
    for word in words:  # wrap in logical order, then reorder each line for display
        trial = f"{line} {word}".strip()
        if draw.textlength(get_display(trial), font=font) > cw * 0.82 and line:
            lines.append(line)
            line = word
        else:
            line = trial
    if line:
        lines.append(line)
    gap = int(size * 1.35)
    y = (ch - gap * len(lines)) // 2
    for ln in lines:
        shown = get_display(ln)
        x = (cw - draw.textlength(shown, font=font)) // 2
        draw.text((x, y), shown, font=font, fill=(245, 243, 238))
        y += gap
    img.save(dst, quality=92)


def _motion(i: int, frames: int) -> str:
    """Alternate zoom-in / zoom-out and drift direction so it doesn't feel looped."""
    step = 0.10 / frames
    if i % 2 == 0:
        z = f"min(1+{step:.6f}*on,1.10)"
    else:
        z = f"max(1.10-{step:.6f}*on,1.0)"
    drift = ["0", "1", "-1"][i % 3]
    x = f"(iw-iw/zoom)/2+({drift})*(iw-iw/zoom)/2*on/{frames}"
    y = "(ih-ih/zoom)/2"
    return f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={W}x{H}:fps={FPS}"


def render(photos: list[Path], out: Path, title: str = "",
           progress: Callable[[str], None] = lambda _: None) -> Path:
    work = out.parent / "frames"
    work.mkdir(parents=True, exist_ok=True)

    stills: list[Path] = []
    if title.strip():
        p = work / "000_title.jpg"
        title_card(title.strip(), p)
        stills.append(p)
    for i, src in enumerate(photos, 1):
        progress(f"מכין תמונה {i} מתוך {len(photos)}")
        p = work / f"{i:03d}.jpg"
        prepare_photo(src, p)
        stills.append(p)

    # One small ffmpeg run per photo keeps memory flat (a single graph with all
    # photos buffers every later input and needs gigabytes). Each segment holds
    # photo i plus the cross-fade into photo i+1; the next segment skips the
    # part of its photo that was already shown inside that fade.
    clip = SECONDS_PER_PHOTO + FADE
    frames = int(round(clip * FPS))
    n = len(stills)
    total = n * SECONDS_PER_PHOTO + FADE
    enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
           "-pix_fmt", "yuv420p", "-r", str(FPS), "-threads", "2"]
    segments: list[Path] = []
    for i in range(n):
        progress(f"מנפיש תמונה {i + 1} מתוך {n}")
        cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
               "-loop", "1", "-framerate", str(FPS), "-t", f"{clip}", "-i", str(stills[i])]
        start = 0 if i == 0 else FADE
        if i + 1 < n:
            cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{clip}", "-i", str(stills[i + 1])]
            graph = (f"[0:v]{_motion(i, frames)},format=yuv420p,setsar=1[a];"
                     f"[1:v]{_motion(i + 1, frames)},format=yuv420p,setsar=1[b];"
                     f"[a][b]xfade=transition=fade:duration={FADE}:offset={SECONDS_PER_PHOTO}[x];"
                     f"[x]trim=start={start}:duration={clip - start},setpts=PTS-STARTPTS[v]")
        else:
            graph = (f"[0:v]{_motion(i, frames)},format=yuv420p,setsar=1,"
                     f"trim=start={start}:duration={clip - start},setpts=PTS-STARTPTS,"
                     f"fade=t=out:st={clip - start - 0.6:.2f}:d=0.6[v]")
        seg = work / f"seg_{i:03d}.mp4"
        cmd += ["-filter_complex", graph, "-map", "[v]", *enc, str(seg)]
        subprocess.run(cmd, check=True, timeout=300)
        segments.append(seg)

    progress("מרכיב את הסרטון")
    listing = work / "segments.txt"
    listing.write_text("".join(f"file '{s.name}'\n" for s in segments))
    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
           "-f", "concat", "-safe", "0", "-i", str(listing)]
    if MUSIC.exists():
        cmd += ["-stream_loop", "-1", "-i", str(MUSIC),
                "-filter_complex", f"[1:a]atrim=0:{total},afade=t=out:st={total - 1.5:.2f}:d=1.5[a]",
                "-map", "0:v", "-map", "[a]", "-c:a", "aac", "-b:a", "128k"]
    cmd += ["-c:v", "copy", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True, timeout=300)
    return out
