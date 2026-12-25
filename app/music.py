"""The music library: a few ready tracks the customer can pick (app/assets/music, listed in library.json),
and the loop that stretches any track to the film's length.

Library tracks are made as loops: no intro, no ending, a length of whole bars. They are kept as FLAC, which
plays gaplessly (MP3 and AAC add silence at the start and end, which would be heard at every seam).
A track shorter than the film is repeated with a short crossfade at each seam; the film's own fade-in and
fade-out (in render.finish) give it a start and an end.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
from pathlib import Path

LIBRARY = Path(__file__).parent / "assets" / "music"
SEAM = 0.25  # seconds of crossfade where a loop meets itself


def tracks() -> list[dict]:
    """The library tracks whose file is present: id, Hebrew and English name."""
    try:
        listed = json.loads((LIBRARY / "library.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [t for t in listed if (LIBRARY / t["file"]).exists()]


def path(track_id: str) -> Path | None:
    for t in tracks():
        if t["id"] == track_id:
            return LIBRARY / t["file"]
    return None


def duration(file: Path) -> float:
    from .render import ffmpeg_exe
    out = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(file)], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0.0


def looped(track: Path, total: float, work: Path) -> Path:
    """The track, long enough for the film: as it is when it is long enough, else repeated with crossfades."""
    from .render import ffmpeg_exe
    length = duration(track)
    if length <= 0 or length >= total:
        return track
    copies = math.ceil((total - SEAM) / (length - SEAM)) + 1
    inputs = sum((["-i", str(track)] for _ in range(copies)), [])
    chain, last = [], "0:a"
    for i in range(1, copies):
        label = f"x{i}"
        chain.append(f"[{last}][{i}:a]acrossfade=d={SEAM}:c1=tri:c2=tri[{label}]")
        last = label
    out = work / "music_loop.wav"
    subprocess.run([ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", *inputs,
                    "-filter_complex", ";".join(chain), "-map", f"[{last}]", str(out)], check=True, timeout=120)
    return out
