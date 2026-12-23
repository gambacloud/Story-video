"""Polaroid album: every moment is a photo card on a sheet of paper. The card shows the photo at its own
shape (a landscape photo stays landscape, no blurred bands) with the caption, title or closing line written
on its white margin. The next card drops onto the pile; the cards before it stay underneath.

Memory stays flat the same way as the plain renderer: one small ffmpeg run per card. Segment i draws card i
live over a still background (paper plus every earlier card, frozen), then card i+1 dropping in. After each
run card i is drawn once more as it lies at the end (in Python) and added to the background for the next
segment, so the pile grows
without any earlier card being re-rendered.
"""
from __future__ import annotations

import math
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Callable

import numpy as np
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from .. import render as R
from ..storyboard import Shot, Storyboard

DROP = 0.9                       # seconds for the next card to land (0.7 felt like a jolt in the first real run)
PAD, MARGIN = 26, 150            # white border around the photo, and the writing margin below it
CARD_RGB = (251, 249, 244)
INK = (70, 64, 56, 255)
ANGLES = (-4, 3, -2, 5, -3, 2, -5, 4)   # each card lands a little differently, never at random


def _window(src: Path) -> tuple[int, int]:
    """The photo's place on the card: its own shape, rounded to landscape 4:3, portrait 3:4 or square."""
    with Image.open(src) as im:
        w, h = ImageOps.exif_transpose(im).size
    ratio = w / h
    shape = 4 / 3 if ratio > 1.15 else 3 / 4 if ratio < 0.87 else 1.0
    max_w, max_h = R.W * 0.82, R.H * 0.66 - MARGIN  # portrait cards were small on a tall screen
    ww = min(max_w, max_h * shape)
    return int(ww) // 2 * 2, int(ww / shape) // 2 * 2


def _photo(src: Path, dst: Path, size: tuple[int, int]) -> None:
    """The photo cropped to its window, with room for the zoom."""
    img = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
    w, h = int(size[0] * R.WORK_SCALE), int(size[1] * R.WORK_SCALE)
    ImageOps.fit(img, (w, h), Image.LANCZOS).save(dst, quality=90)


def _frame(size: tuple[int, int], text: str, big: bool, dst: Path) -> tuple[int, int]:
    """The white card with a transparent window for the moving photo and the words on its margin."""
    cw, ch = size[0] + 2 * PAD, size[1] + PAD + MARGIN
    card = Image.new("RGBA", (cw, ch), CARD_RGB + (255,))
    card.paste((0, 0, 0, 0), (PAD, PAD, PAD + size[0], PAD + size[1]))
    if text:
        draw = ImageDraw.Draw(card)
        font = R._font(44 if big else 36)
        lines = R._wrap(text, font, cw - 2 * PAD, draw)[:2]
        gap = int(font.size * 1.3)
        top = PAD + size[1] + (MARGIN - gap * len(lines)) // 2
        for i, ln in enumerate(lines):
            shown = get_display(ln)
            draw.text(((cw - draw.textlength(shown, font=font)) // 2, top + i * gap), shown, font=font, fill=INK)
    card.save(dst)
    return cw, ch


def _rotated_size(cw: int, ch: int, angle: float) -> tuple[int, int]:
    a = math.radians(abs(angle))
    return (int(math.ceil(cw * math.cos(a) + ch * math.sin(a))) // 2 * 2 + 2,
            int(math.ceil(cw * math.sin(a) + ch * math.cos(a))) // 2 * 2 + 2)


def _shadow(rw: int, rh: int, cw: int, ch: int, angle: float, dst: Path) -> None:
    """A soft shadow the shape of the tilted card, a little lower than it."""
    m = 40
    sh = Image.new("L", (rw + 2 * m, rh + 2 * m), 0)
    # ffmpeg's rotate turns clockwise for a positive angle, Pillow counter-clockwise: hence -angle
    card = Image.new("L", (cw, ch), 110).rotate(-angle, resample=Image.BICUBIC, expand=True)
    sh.paste(card, (m + (rw - card.width) // 2, m + (rh - card.height) // 2))
    sh = sh.filter(ImageFilter.GaussianBlur(16))
    out = Image.new("RGBA", sh.size, (40, 28, 15, 0))
    out.putalpha(sh)
    out.save(dst)


def _last_photo(card: dict, clip: Path | None, work: Path) -> Image.Image:
    """What the photo window shows at the end of the card's time: the end of its zoom or of its AI clip."""
    ww, wh = card["size"]
    if clip is not None:
        frame = work / f"{clip.stem}_end.png"
        subprocess.run([R.ffmpeg_exe(), "-v", "error", "-y", "-sseof", "-0.2", "-i", str(clip), "-update", "1",
                        "-frames:v", "1", str(frame)], check=True, timeout=60)
        return ImageOps.fit(Image.open(frame).convert("RGB"), (ww, wh), Image.LANCZOS)
    img = Image.open(card["still"]).convert("RGB")
    iw, ih = img.size
    motion = card["shot"].motion
    if motion == "zoom_in":
        z, fx = 1 + R.ZOOM, 0.5
    elif motion in ("pan_left", "pan_right"):
        z, fx = R.PAN_ZOOM, 0.0 if motion == "pan_left" else 1.0
    else:  # zoom_out and static end on the whole photo
        z, fx = 1.0, 0.5
    cw, ch = iw / z, ih / z
    left, top = (iw - cw) * fx, (ih - ch) / 2
    return img.crop((int(left), int(top), int(left + cw), int(top + ch))).resize((ww, wh), Image.LANCZOS)


def _resting_card(card: dict, clip: Path | None, work: Path) -> Image.Image:
    """The card as it lies once the next one has landed: its last frame, framed and tilted, for the pile."""
    frame = Image.open(card["frame"]).convert("RGBA")
    full = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    full.paste(_last_photo(card, clip, work), (PAD, PAD))
    full.alpha_composite(frame)
    tilted = full.rotate(-card["angle"], resample=Image.BICUBIC, expand=True)
    out = Image.new("RGBA", (card["rw"], card["rh"]), (0, 0, 0, 0))
    out.alpha_composite(tilted, ((card["rw"] - tilted.width) // 2, (card["rh"] - tilted.height) // 2))
    return out


def _paper(dst: Path) -> None:
    rng = np.random.default_rng(7)
    base = np.zeros((R.H, R.W, 3), np.float32)
    base[:] = (236, 228, 213)
    n = rng.normal(0, 1, (R.H // 8, R.W // 8))
    n = ((n - n.min()) / np.ptp(n) * 255).astype(np.uint8)
    n = np.asarray(Image.fromarray(n).resize((R.W, R.H), Image.BICUBIC)).astype(np.float32)
    base += ((n - 128) / 128 * 5)[:, :, None] + rng.normal(0, 1.6, (R.H, R.W, 1))
    y, x = np.mgrid[0:R.H, 0:R.W]
    v = 1 - 0.44 * (((x - R.W / 2) / R.W) ** 2 + ((y - R.H / 2) / R.H) ** 2)
    Image.fromarray(np.clip(base * v[:, :, None], 0, 255).astype(np.uint8)).save(dst)


def render_polaroid(photos: list[Path], out: Path, storyboard: Storyboard, music: Path | None = None,
                    progress: Callable[[str], None] = lambda _: None,
                    make_clips: R.ClipMaker | None = None) -> Path:
    R.set_canvas(storyboard.orientation)
    W, H, FPS = R.W, R.H, R.FPS
    work = out.parent / "frames"
    work.mkdir(parents=True, exist_ok=True)
    grade = R.GRADES.get(storyboard.mood, "")
    cx, cy = W // 2, int(H * 0.47)

    # Each card: photo still, frame PNG, shadow PNG, sizes and angle.
    cards = []
    shots = storyboard.shots
    for n, shot in enumerate(shots):
        progress(f"מכין תמונה {n + 1} מתוך {len(shots)}")
        size = _window(photos[shot.photo])
        still = work / f"photo_{n:03d}.jpg"
        _photo(photos[shot.photo], still, size)
        text, big = shot.caption.strip(), False
        if n == 0 and storyboard.title.strip():
            text, big = storyboard.title.strip(), True
            shot = replace(shot, seconds=max(shot.seconds, 3.5))
        elif n == len(shots) - 1 and storyboard.closing.strip():
            text, big = storyboard.closing.strip(), True
            shot = replace(shot, seconds=max(shot.seconds, 4.0))
        frame = work / f"card_{n:03d}.png"
        cw, ch = _frame(size, text, big, frame)
        angle = ANGLES[n % len(ANGLES)]
        rw, rh = _rotated_size(cw, ch, angle)
        shadow = work / f"shadow_{n:03d}.png"
        _shadow(rw, rh, cw, ch, angle, shadow)
        cards.append(dict(shot=shot, still=still, size=size, frame=frame, shadow=shadow, angle=angle,
                          rw=rw, rh=rh, x=cx - rw // 2, y=cy - rh // 2))

    clips: dict[int, Path] = {}
    if make_clips and any(c["shot"].animate for c in cards):
        progress(f"מנפישים {sum(c['shot'].animate for c in cards)} תמונות, זה לוקח כמה דקות")
        clips = make_clips({i: c["still"] for i, c in enumerate(cards)}, work)

    background = work / "paper.png"
    _paper(background)
    enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-r", str(FPS),
           "-threads", "2"]
    segments: list[Path] = []
    for i, card in enumerate(cards):
        progress(f"מנפיש תמונה {i + 1} מתוך {len(cards)}")
        shot: Shot = card["shot"]
        nxt = cards[i + 1] if i + 1 < len(cards) else None
        inputs: list[str] = []
        count = 0

        def add(args: list[str]) -> int:
            nonlocal count
            inputs.extend(args)
            count += 1
            return count - 1

        def card_chain(c: dict, label: str, seconds: float) -> str:
            """Moving photo inside its frame, tilted, as an RGBA stream `seconds` long."""
            ww, wh = c["size"]
            video = clips.get(cards.index(c))
            if video is not None:
                src = add(["-threads", "2", "-i", str(video)])
                body = (f"[{src}:v]scale={ww}:{wh}:force_original_aspect_ratio=increase,crop={ww}:{wh},"
                        f"fps={FPS},setsar=1,tpad=stop_mode=clone:stop_duration=8,"
                        f"trim=duration={seconds:.3f},setpts=PTS-STARTPTS")
            else:
                src = add(["-loop", "1", "-framerate", str(FPS), "-t", f"{seconds:.3f}", "-i", str(c["still"])])
                body = f"[{src}:v]{R._motion(c['shot'].motion, int(round(seconds * FPS)))}".replace(
                    f"s={W}x{H}", f"s={ww}x{wh}")
            frame = add(["-i", str(c["frame"])])
            a = c["angle"]
            return (f"{body},format=rgba,pad={ww + 2 * PAD}:{wh + PAD + MARGIN}:{PAD}:{PAD}:color=0x00000000"
                    f"[{label}p];[{label}p][{frame}:v]overlay=0:0:eof_action=repeat,"
                    f"rotate={a}*PI/180:ow={c['rw']}:oh={c['rh']}:fillcolor=none:bilinear=1,"
                    f"fps={FPS},settb=1/{FPS}[{label}]")

        length = shot.seconds + (DROP if nxt else 0)
        start = 0.0 if i == 0 else DROP
        bg = add(["-loop", "1", "-framerate", str(FPS), "-t", f"{length:.3f}", "-i", str(background)])
        sha = add(["-i", str(card["shadow"])])
        parts = [card_chain(card, "a", length),
                 f"[{bg}:v]format=rgba[bg]",
                 f"[bg][{sha}:v]overlay={card['x'] - 40}:{card['y'] - 28}:eof_action=repeat[bg1]",
                 f"[bg1][a]overlay={card['x']}:{card['y']}:eof_action=pass[m]"]
        top = "m"
        if nxt:
            # The next card drops in from the upper corner and lands with an ease-out, from shot.seconds on.
            t0 = shot.seconds
            p = f"min(max((t-{t0})/{DROP},0),1)"
            ease = f"(1-pow(1-{p},3))"
            dx, dy = int(W * 0.55), int(-H * 0.45)
            x = f"{nxt['x']}+{dx}*(1-{ease})"
            y = f"{nxt['y']}+({dy})*(1-{ease})"
            # Transparent frames in front of it, not a timestamp offset: with an offset, overlay holds every
            # frame of the main stream until the card arrives (350 MB and a stall in the first test).
            parts.append(card_chain(nxt, "b", DROP).replace(
                f"settb=1/{FPS}[b]", f"settb=1/{FPS},tpad=start_duration={t0:.3f}:color=black@0.0[b]"))
            shb = add(["-i", str(nxt["shadow"])])
            parts.append(f"[{shb}:v]loop=loop=-1:size=1,trim=duration={length:.3f},fps={FPS},"
                         f"format=rgba,setpts=PTS-STARTPTS[sb]")
            parts.append(f"[m][sb]overlay=x='{x}-40+30*(1-{ease})':y='{y}-28+40*(1-{ease})':"
                         f"enable='gte(t,{t0})'[m2]")
            parts.append(f"[m2][b]overlay=x='{x}':y='{y}':eof_action=pass[m3]")
            top = "m3"
        fade = "" if nxt else f",fade=t=out:st={max(length - start - 0.6, 0):.2f}:d=0.6"
        parts.append(f"[{top}]trim=start={start}:duration={length - start:.3f},setpts=PTS-STARTPTS,"
                     f"format=yuv420p{grade}{fade}[v]")
        seg = work / f"seg_{i:03d}.mp4"
        cmd = [R.ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-filter_complex_threads", "1",
               *inputs, "-filter_complex", ";".join(parts), "-map", "[v]", *enc, str(seg)]
        subprocess.run(cmd, check=True, timeout=300)
        segments.append(seg)
        if nxt:  # card i joins the pile: the next segment's background is paper plus every card so far
            pile = Image.open(background).convert("RGBA")
            pile.alpha_composite(Image.open(card["shadow"]), (card["x"] - 40, card["y"] - 28))
            pile.alpha_composite(_resting_card(card, clips.get(i), work), (card["x"], card["y"]))
            background = work / f"pile_{i:03d}.png"
            pile.convert("RGB").save(background)

    progress("מרכיב את הסרטון")
    total = sum(c["shot"].seconds for c in cards)
    return R.finish(segments, total, music, out, work)
