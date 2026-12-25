"""Turn a generated music track into a library loop.

    python tools/make_loop.py SOURCE NAME [--min 18]

Finds where the track fades (models often add an ending even when told not to), then the loop [S, E) whose
1.5 s after E sounds most like the 1.5 s after S (S may skip an intro, up to 6 s), at least --min seconds long.
Writes app/assets/music/NAME.flac (FLAC: gapless), NAME.preview.mp3 (10 s, for the page's play button) and /tmp/NAME-loop-preview.mp3, 50 s with the seams, to listen
to before committing. Add NAME to app/assets/music/library.json with its Hebrew and English names.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.music import LIBRARY, looped  # noqa: E402
from app.render import ffmpeg_exe  # noqa: E402

SR, N, HOP = 22050, 2048, 512
FPS = SR / HOP


def mono(path: str) -> np.ndarray:
    raw = subprocess.run([ffmpeg_exe(), "-v", "error", "-i", path, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32)


def fade_start(a: np.ndarray) -> float:
    """Where the loudness drops 6 dB under the body of the track and stays there."""
    w = SR // 2
    db = np.array([20 * np.log10(np.sqrt((a[i:i + w] ** 2).mean()) + 1e-9) for i in range(0, len(a) - w, w)])
    body = np.median(db[:40])
    return next((i * 0.5 for i in range(10, len(db)) if db[i:i + 3].max() < body - 6), len(a) / SR)


def best_loop(a: np.ndarray, end_limit: float, min_len: float) -> tuple[float, float, float]:
    S = np.log1p(np.array([np.abs(np.fft.rfft(a[i:i + N] * np.hanning(N)))[:400] for i in range(0, len(a) - N, HOP)]))
    S /= np.linalg.norm(S, axis=1, keepdims=True) + 1e-9
    D = S @ S.T
    W = int(1.5 * FPS)
    best = (0.0, 0.0, 0.0)
    for s in range(int(6 * FPS)):
        for e in range(s + int(min_len * FPS), int((end_limit - 1.6) * FPS)):
            if e + W >= len(S):
                break
            score = np.trace(D[s:s + W, e:e + W]) / W
            if score > best[0]:
                best = (score, s / FPS, e / FPS)
    return best


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("name")
    ap.add_argument("--min", type=float, default=18.0, help="shortest loop, seconds")
    args = ap.parse_args()
    a = mono(args.source)
    fade = fade_start(a)
    score, start, end = best_loop(a, fade, args.min)
    if end <= start:
        sys.exit(f"no loop of {args.min}s fits before the fade at {fade:.1f}s; try --min 12")
    dst = LIBRARY / f"{args.name}.flac"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-i", args.source, "-af",
                    f"atrim={start:.3f}:{end:.3f},asetpts=PTS-STARTPTS", "-c:a", "flac", str(dst)], check=True)
    work = Path("/tmp") / f"loop-{args.name}"
    work.mkdir(exist_ok=True)
    preview = Path("/tmp") / f"{args.name}-loop-preview.mp3"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-i", str(looped(dst, 50, work)), "-af",
                    "atrim=0:50,afade=t=in:d=0.4,afade=t=out:st=48.5:d=1.5", "-b:a", "192k", str(preview)], check=True)
    sample = LIBRARY / f"{args.name}.preview.mp3"  # what the page's play button plays
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-i", str(dst), "-af",
                    "atrim=0:10,afade=t=in:d=0.2,afade=t=out:st=8.5:d=1.5", "-ac", "2", "-b:a", "96k", str(sample)],
                   check=True)
    length = end - start
    seams = [round((length - 0.25) * k, 1) for k in (1, 2, 3) if (length - 0.25) * k < 50]
    grade = "good" if score > 0.8 else "fair: listen to the seams" if score > 0.7 else "weak: consider another take"
    print(f"{dst.name}: {start:.2f}s to {end:.2f}s ({length:.1f}s), seam similarity {score:.2f} ({grade}); "
          f"fade found at {fade:.1f}s; preview {preview} with seams at {seams}")


if __name__ == "__main__":
    main()
