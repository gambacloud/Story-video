"""Execute a storyboard: photos in, a short vertical story video out.

The renderer decides nothing. Motion, timing, transitions, captions and the
colour mood all come from the storyboard (see storyboard.py).
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Callable

from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from . import sparkle
from .storyboard import Shot, Storyboard

W, H = 720, 1280          # current canvas; set per job by set_canvas (renders run one at a time)


def set_canvas(orientation: str) -> None:
    """Portrait 720x1280 (phones, stories) or landscape 1280x720 (TV). Renders are serialised by the
    app's render slot, so a module-level canvas is safe; move it into a parameter before rendering in parallel."""
    global W, H
    W, H = (1280, 720) if orientation == "landscape" else (720, 1280)
FPS = 30
FADE = 0.5                # transition length, overlaps neighbouring shots
WORK_SCALE = 1.5          # photos are prepared at 1.5x: enough for an 18% zoom, half the memory of 2x

ASSETS = Path(__file__).parent / "assets"
FONT = ASSETS / "DejaVuSans-Bold.ttf"
DEFAULT_MUSIC = ASSETS / "music.mp3"   # used when the customer uploads none

GRADES = {
    "neutral": "",
    # Nostalgic adds a soft vignette and fine moving film grain: an old-film feel for almost no CPU.
    "nostalgic": ",colorbalance=rs=0.06:gs=0.02:bs=-0.06,eq=saturation=0.85:contrast=1.03,"
                 "vignette=PI/5,noise=alls=6:allf=t",
    "joyful": ",eq=saturation=1.25:contrast=1.05",
}


def ffmpeg_exe() -> str:
    exe = os.environ.get("FFMPEG_BINARY")
    if exe:
        return exe
    import imageio_ffmpeg  # ships a static ffmpeg build, works on Heroku as-is
    return imageio_ffmpeg.get_ffmpeg_exe()


def _font(size: int) -> ImageFont.FreeTypeFont:
    # BASIC layout: python-bidi already reordered the Hebrew, raqm must not do it again.
    return ImageFont.truetype(str(FONT), size, layout_engine=ImageFont.Layout.BASIC)


def _wrap(text: str, font: ImageFont.FreeTypeFont, width: float, draw: ImageDraw.ImageDraw) -> list[str]:
    lines, line = [], ""
    for word in text.split():  # wrap in logical order, reorder each line for display later
        trial = f"{line} {word}".strip()
        if line and draw.textlength(get_display(trial), font=font) > width:
            lines.append(line)
            line = word
        else:
            line = trial
    return lines + ([line] if line else [])


def prepare_photo(src: Path, dst: Path) -> None:
    """Fit any photo into the 9:16 frame: blurred fill behind, whole photo in front."""
    cw, ch = int(W * WORK_SCALE), int(H * WORK_SCALE)
    img = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
    bg = ImageOps.fit(img, (cw // 8, ch // 8), Image.LANCZOS).filter(ImageFilter.GaussianBlur(6))
    bg = Image.blend(bg.resize((cw, ch)), Image.new("RGB", (cw, ch)), 0.35)
    fg = img.copy()
    fg.thumbnail((cw, ch), Image.LANCZOS)
    bg.paste(fg, ((cw - fg.width) // 2, (ch - fg.height) // 2))
    bg.save(dst, quality=90)


def headline_layer(text: str, dst: Path, size: int = 64) -> None:
    """Opening title or closing line over a photo: large text on a soft dark band, lower third."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = _font(size)
    lines = _wrap(text, font, W * 0.84, draw)
    gap = int(size * 1.3)
    block = gap * len(lines)
    top = int(H * 0.62) - block // 2
    for y in range(top - 120, top + block + 120):  # band fades in and out vertically
        edge = min(y - (top - 120), (top + block + 120) - y)
        alpha = int(150 * min(edge / 90, 1))
        draw.line([(0, y), (W, y)], fill=(0, 0, 0, alpha))
    for i, ln in enumerate(lines):
        shown = get_display(ln)
        draw.text(((W - draw.textlength(shown, font=font)) // 2, top + i * gap), shown,
                  font=font, fill=(250, 248, 242, 255))
    img.save(dst)


def caption_layer(text: str, dst: Path) -> None:
    """A transparent full-frame PNG with the caption near the bottom; laid over the moving photo."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = _font(40)
    lines = _wrap(text, font, W * 0.84, draw)
    gap = 54
    top = H - 150 - gap * len(lines)
    draw.rectangle([0, top - 24, W, top + gap * len(lines) + 16], fill=(0, 0, 0, 110))
    for i, ln in enumerate(lines):
        shown = get_display(ln)
        draw.text(((W - draw.textlength(shown, font=font)) // 2, top + i * gap), shown,
                  font=font, fill=(255, 255, 255, 255))
    img.save(dst)


JOIN_SECONDS = 0.3  # overlap between continuous clips
ZOOM = 0.18      # how far a zoom travels (was 0.10: customers found it too still)
PAN_ZOOM = 1.15  # pans need room to travel


def _motion(kind: str, frames: int) -> str:
    """Ken Burns move with ease-in-out (smoothstep), so a shot starts and settles gently."""
    last = max(frames - 1, 1)
    e = f"(on/{last})*(on/{last})*(3-2*(on/{last}))"
    centre_x, centre_y = "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
    if kind == "zoom_out":
        z, x = f"{1 + ZOOM}-{ZOOM}*{e}", centre_x
    elif kind == "pan_left":
        z, x = f"{PAN_ZOOM}", f"(iw-iw/zoom)*(1-{e})"
    elif kind == "pan_right":
        z, x = f"{PAN_ZOOM}", f"(iw-iw/zoom)*{e}"
    elif kind == "static":
        z, x = "1.0", "0"
    else:  # zoom_in
        z, x = f"1+{ZOOM}*{e}", centre_x
    return f"zoompan=z='{z}':x='{x}':y='{centre_y}':d={frames}:s={W}x{H}:fps={FPS}"


ClipMaker = Callable[[dict[int, Path], Path], dict[int, Path]]


def render(photos: list[Path], out: Path, storyboard: Storyboard, music: Path | None = None,
           progress: Callable[[str], None] = lambda _: None,
           make_clips: ClipMaker | None = None) -> Path:
    """make_clips(stills by shot position, work dir) -> clips by shot position, for animated shots."""
    set_canvas(storyboard.orientation)
    work = out.parent / "frames"
    work.mkdir(parents=True, exist_ok=True)
    grade = GRADES.get(storyboard.mood, "")

    # Resolve the storyboard into concrete shots: (still image, caption layer or None, Shot).
    # The title sits over the opening photo and the closing line over the last one:
    # no separate black cards. Those two shots get a little more time to be read.
    plan: list[tuple[Path, Path | None, Shot]] = []
    shots = storyboard.shots
    for n, shot in enumerate(shots, 1):
        progress(f"מכין תמונה {n} מתוך {len(shots)}")
        still = work / f"shot_{n:03d}.jpg"
        prepare_photo(photos[shot.photo], still)
        layer = None
        if n == 1 and storyboard.title.strip():
            layer = work / "title.png"
            headline_layer(storyboard.title.strip(), layer, size=64)
            shot = replace(shot, seconds=max(shot.seconds, 3.5))
        elif n == len(shots) and storyboard.closing.strip():
            layer = work / "closing.png"
            headline_layer(storyboard.closing.strip(), layer, size=52)
            shot = replace(shot, seconds=max(shot.seconds, 4.0))
        elif shot.caption.strip():
            layer = work / f"caption_{n:03d}.png"
            caption_layer(shot.caption.strip(), layer)
        plan.append((still, layer, shot))

    clips: dict[int, Path] = {}
    if make_clips and any(shot.animate for _, _, shot in plan):
        progress(f"מנפישים {sum(s.animate for _, _, s in plan)} תמונות, זה לוקח כמה דקות")
        clips = make_clips({i: still for i, (still, _, _) in enumerate(plan)}, work)

    # One small ffmpeg run per shot keeps memory flat (a single graph with all
    # photos buffers every later input and needs gigabytes). Segment i holds
    # shot i plus the transition into shot i+1; segment i+1 then skips the part
    # of its shot already shown inside that transition.
    enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
           "-pix_fmt", "yuv420p", "-r", str(FPS), "-threads", "2"]
    segments: list[Path] = []
    for i, (still, layer, shot) in enumerate(plan):
        progress(f"מנפיש תמונה {i + 1} מתוך {len(plan)}")
        inputs: list[str] = []

        count = 0

        def add(path: Path, seconds: float | None = None) -> int:
            nonlocal count
            if seconds is None:  # a single frame; overlay keeps repeating it
                inputs.extend(["-i", str(path)])
            else:
                inputs.extend(["-loop", "1", "-framerate", str(FPS), "-t", f"{seconds:.3f}", "-i", str(path)])
            count += 1
            return count - 1

        def add_video(path: Path) -> int:
            nonlocal count
            inputs.extend(["-i", str(path)])
            count += 1
            return count - 1

        def chain(still_path: Path, layer_path: Path | None, s: Shot, label: str, keep: float | None = None,
                  video: Path | None = None) -> str:
            # keep: only the first `keep` seconds are needed (the next shot inside a
            # transition). Cutting it short stops ffmpeg queueing frames it never uses.
            clip = s.seconds + FADE
            if video is not None:  # an AI clip replaces the zoom; hold its last frame if it runs short
                src = add_video(video)
                graph = (f"[{src}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                         f"fps={FPS},setsar=1,tpad=stop_mode=clone:stop_duration=8,"
                         f"trim=duration={keep or clip},setpts=PTS-STARTPTS,fps={FPS},settb=1/{FPS},"
                         f"format=yuv420p{grade}")  # tpad/trim drop the frame rate; xfade needs it back
            else:
                src = add(still_path, clip)
                cut = f",trim=duration={keep}" if keep else ""
                graph = f"[{src}:v]{_motion(s.motion, int(round(clip * FPS)))}{cut},format=yuv420p,setsar=1{grade}"
            if layer_path is None:
                return f"{graph}[{label}]"
            # One still frame, not a looped stream: a looped caption runs ahead of the
            # slow zoompan and overlay queues its frames (about +150 MB per caption).
            cap = add(layer_path)
            return f"{graph}[{label}_p];[{label}_p][{cap}:v]overlay=0:0:eof_action=repeat,format=yuv420p[{label}]"

        start = 0.0 if i == 0 else FADE
        length = shot.seconds + FADE - start
        parts = [chain(still, layer, shot, "a", video=clips.get(i))]
        if i + 1 < len(plan):
            nxt_still, nxt_layer, nxt = plan[i + 1]
            parts.append(chain(nxt_still, nxt_layer, nxt, "b", keep=FADE, video=clips.get(i + 1)))
            parts.append(f"[a][b]xfade=transition={shot.transition}:duration={FADE}:offset={shot.seconds}[x]")
            parts.append(f"[x]trim=start={start}:duration={length:.3f},setpts=PTS-STARTPTS[v]")
        else:
            parts.append(f"[a]trim=start={start}:duration={length:.3f},setpts=PTS-STARTPTS,"
                         f"fade=t=out:st={max(length - 0.6, 0):.2f}:d=0.6[v]")
        seg = work / f"seg_{i:03d}.mp4"
        cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-filter_complex_threads", "1", *inputs,
               "-filter_complex", ";".join(parts), "-map", "[v]", *enc, str(seg)]
        subprocess.run(cmd, check=True, timeout=300)
        segments.append(seg)

    progress("מרכיב את הסרטון")
    return finish(segments, sum(s.seconds for _, _, s in plan) + FADE, music, out, work)


def finish(segments: list[Path], total: float, music: Path | None, out: Path, work: Path) -> Path:
    """Join the segments without re-encoding and lay the music under them, trimmed and faded."""
    listing = work / "segments.txt"
    listing.write_text("".join(f"file '{s.name}'\n" for s in segments))
    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
           "-f", "concat", "-safe", "0", "-i", str(listing)]
    track = music if music and music.exists() else (DEFAULT_MUSIC if DEFAULT_MUSIC.exists() else None)
    if track:
        from .music import looped
        track = looped(track, total, work)  # repeated with soft seams when shorter than the film
        cmd += ["-stream_loop", "-1", "-i", str(track),
                "-filter_complex",
                f"[1:a]atrim=0:{total:.3f},asetpts=PTS-STARTPTS,afade=t=in:d=0.4,"
                f"afade=t=out:st={max(total - 1.5, 0):.2f}:d=1.5[a]",
                "-map", "0:v", "-map", "[a]", "-c:a", "aac", "-b:a", "128k", "-shortest"]
    cmd += ["-c:v", "copy", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True, timeout=300)
    return out


def render_continuous(photos: list[Path], out: Path, storyboard: Storyboard, music: Path | None = None,
                      progress: Callable[[str], None] = lambda _: None,
                      make_clips: ClipMaker | None = None, clip_seconds: float = 5.0) -> Path:
    """One unbroken take: each shot is an AI clip that starts on its photo and ends on the next one
    (first-last frame), so pieces are simply joined, with no transitions of our own.
    A clip that failed becomes a zoom on its photo that dissolves into the next photo, so the join still holds."""
    set_canvas(storyboard.orientation)
    work = out.parent / "frames"
    work.mkdir(parents=True, exist_ok=True)
    # The colour look is applied once, in the final pass over the joined video: per piece it would sit on
    # top of the zooms and clips in the same graph and push memory past a small dyno.
    final_grade = GRADES.get(storyboard.mood, "").lstrip(",")
    grade = ""
    shots = storyboard.shots
    stills: dict[int, Path] = {}
    layers: dict[int, Path] = {}
    for i, shot in enumerate(shots):
        progress(f"מכין תמונה {i + 1} מתוך {len(shots)}")
        stills[i] = work / f"shot_{i:03d}.jpg"
        prepare_photo(photos[shot.photo], stills[i])
        if i == 0 and storyboard.title.strip():
            layers[i] = work / "title.png"
            headline_layer(storyboard.title.strip(), layers[i], size=64)
        elif i == len(shots) - 1 and storyboard.closing.strip():
            layers[i] = work / "closing.png"
            headline_layer(storyboard.closing.strip(), layers[i], size=52)
        elif shot.caption.strip():
            layers[i] = work / f"caption_{i:03d}.png"
            caption_layer(shot.caption.strip(), layers[i])

    progress(f"מנפישים {len(shots)} קטעים ברצף, זה לוקח כמה דקות")
    clips = make_clips(stills, work) if make_clips else {}

    enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
           "-pix_fmt", "yuv420p", "-r", str(FPS), "-threads", "2"]
    frames = int(round(clip_seconds * FPS))
    join = JOIN_SECONDS

    def base(i: int, add, label: str, keep: float | None = None) -> str:
        """Filter for shot i's moving picture (AI clip, or the zoom fallback), graded, cut to `keep` s if given."""
        shot, length = shots[i], keep or clip_seconds
        if i in clips:
            src = add(["-threads", "2", "-i", str(clips[i])])  # fewer decoder threads, fewer frames in flight
            return (f"[{src}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},setsar=1,"
                    f"tpad=stop_mode=clone:stop_duration=8,trim=duration={length},setpts=PTS-STARTPTS,"
                    f"fps={FPS},settb=1/{FPS},format=yuv420p{grade}[{label}]")
        a = add(["-loop", "1", "-framerate", str(FPS), "-t", f"{clip_seconds}", "-i", str(stills[i])])
        zoom = f"[{a}:v]{_motion(shot.motion, frames)},format=yuv420p,setsar=1{grade}"
        if i + 1 < len(shots) and keep is None:  # failed clip: zoom dissolving into the next photo (a head needs only the zoom)
            b = add(["-loop", "1", "-framerate", str(FPS), "-t", "1", "-i", str(stills[i + 1])])
            graph = (f"{zoom}[{label}z];[{b}:v]{_motion('static', FPS)},format=yuv420p,setsar=1{grade}[{label}s];"
                     f"[{label}z][{label}s]xfade=transition=fade:duration=1:offset={clip_seconds - 1}[{label}f]")
        else:
            graph = f"{zoom}[{label}f]"
        return graph + f";[{label}f]trim=duration={length},setpts=PTS-STARTPTS,fps={FPS},settb=1/{FPS}[{label}]"

    # Each piece = shot i (from where the previous piece's blend ended) plus a short dissolve into the
    # first `join` seconds of shot i+1. A model ends *near* the next photo, not exactly on it; the
    # overlap hides that jump. The next shot comes in trimmed, so ffmpeg queues almost nothing.
    pieces: list[Path] = []
    for i, shot in enumerate(shots):
        progress(f"מחבר קטע {i + 1} מתוך {len(shots)}")
        inputs: list[str] = []

        def add(args: list[str]) -> int:
            inputs.extend(args)
            return sum(1 for x in inputs if x == "-i") - 1

        last = i == len(shots) - 1
        graph = base(i, add, "m")
        label = "m"
        if i in layers:
            lay = add(["-i", str(layers[i])])
            graph += f";[m][{lay}:v]overlay=0:0:eof_action=repeat,format=yuv420p,fps={FPS},settb=1/{FPS}[ml]"
            label = "ml"
        if not last:
            graph += ";" + base(i + 1, add, "n", keep=join)
            graph += f";[{label}][n]xfade=transition=fade:duration={join}:offset={clip_seconds - join}[j]"
            label = "j"
        start = 0 if i == 0 else join
        length = clip_seconds - start
        fades = [f"trim=start={start}:duration={length},setpts=PTS-STARTPTS"]
        if i == 0:
            fades.append("fade=t=in:st=0:d=0.5")
        if last:
            fades.append(f"fade=t=out:st={length - 0.8:.2f}:d=0.8")
        graph += f";[{label}]{','.join(fades)}[v]"
        piece = work / f"piece_{i:03d}.mp4"
        cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-filter_complex_threads", "1",
               *inputs, "-filter_complex", graph, "-map", "[v]", *enc, str(piece)]
        subprocess.run(cmd, check=True, timeout=300)
        pieces.append(piece)

    progress("מרכיב את הסרטון")
    total = clip_seconds * len(shots) - join * (len(shots) - 1)
    listing = work / "pieces.txt"
    listing.write_text("".join(f"file '{p.name}'\n" for p in pieces))
    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
           "-f", "concat", "-safe", "0", "-i", str(listing)]
    track = music if music and music.exists() else (DEFAULT_MUSIC if DEFAULT_MUSIC.exists() else None)
    # Video look and music go in ONE filter_complex: -vf next to a -filter_complex with -shortest makes
    # ffmpeg buffer the whole video (measured 530 MB against 190 MB).
    graph, maps = [], []
    inputs = 1
    if track:
        cmd += ["-stream_loop", "-1", "-i", str(track)]
        inputs += 1
    shine = ""
    if sparkle.enabled() and len(pieces) > 1:  # a burst of light over each seam (test setting)
        seams = [clip_seconds + k * (clip_seconds - join) for k in range(len(pieces) - 1)]
        progress("מוסיף ניצוצות במעברים")
        cmd += ["-i", str(sparkle.track(seams, total, W, H, FPS, ffmpeg_exe(), work / "sparkle.mp4"))]
        # Screen on brightness only, the film's own colour kept: in RGB (gbrp) this pass took 288 MB, not 160.
        shine = (f";[{inputs}:v]format=yuv420p[sp];[base][sp]blend=c0_mode=screen:c1_mode=normal:"
                 f"c2_mode=normal,format=yuv420p")  # normal = the first input, the film
    if final_grade or shine:
        graph.append(f"[0:v]{final_grade or 'null'}" + (",format=yuv420p[base]" + shine if shine else "") + "[v]")
        maps += ["-map", "[v]"]
    else:
        maps += ["-map", "0:v"]
    if track:
        graph.append(f"[1:a]atrim=0:{total:.3f},asetpts=PTS-STARTPTS,afade=t=in:d=0.4,"
                     f"afade=t=out:st={max(total - 1.5, 0):.2f}:d=1.5[a]")
        maps += ["-map", "[a]", "-c:a", "aac", "-b:a", "128k", "-shortest"]
    if graph:
        cmd += ["-filter_complex", ";".join(graph)]
    cmd += maps
    cmd += [*enc] if final_grade or shine else ["-c:v", "copy"]
    cmd += ["-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True, timeout=600)
    return out
