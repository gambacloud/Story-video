"""What the uploaded photos tell us about themselves (EXIF).

Used by the debug panel today; later by the storyboard (order by date taken,
place names from GPS). Many photos arrive stripped: WhatsApp, screenshots,
Telegram "photo" mode and some iPhone share sheets remove date and location.
"""
from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path

from PIL import Image

EXIF_IFD, GPS_IFD = 0x8769, 0x8825
DATETIME_ORIGINAL, OFFSET_ORIGINAL, DATETIME = 36867, 36881, 306
MAKE, MODEL, SOFTWARE, ORIENTATION = 271, 272, 305, 274


def _gps_degrees(values, ref) -> float | None:
    try:
        d, m, s = (float(v) for v in values)
    except (TypeError, ValueError):
        return None
    deg = d + m / 60 + s / 3600
    # Phones with location off often still write the GPS tags, as 0/0 (NaN) or zeros.
    if not math.isfinite(deg) or deg == 0:
        return None
    return round(-deg if ref in ("S", "W") else deg, 5)


def extract(path: Path, original_name: str = "") -> dict:
    info: dict = {"file": original_name or path.name, "size_kb": round(path.stat().st_size / 1024)}
    try:
        with Image.open(path) as img:
            info.update(format=img.format, width=img.width, height=img.height)
            exif = img.getexif()
    except Exception as exc:  # unreadable file: say so instead of failing the panel
        info["error"] = str(exc)[:120]
        return info
    sub = exif.get_ifd(EXIF_IFD) if exif else {}
    gps = exif.get_ifd(GPS_IFD) if exif else {}
    taken = sub.get(DATETIME_ORIGINAL) or exif.get(DATETIME)
    info["has_exif"] = bool(exif)
    info["taken"] = str(taken).strip() if taken else None
    info["taken_source"] = "original" if sub.get(DATETIME_ORIGINAL) else ("file" if taken else None)
    info["utc_offset"] = sub.get(OFFSET_ORIGINAL)
    camera = " ".join(str(exif.get(t, "")).strip() for t in (MAKE, MODEL)).strip()
    info["camera"] = camera or None
    info["software"] = (str(exif.get(SOFTWARE)).strip() or None) if exif.get(SOFTWARE) else None
    info["orientation"] = exif.get(ORIENTATION)
    lat = _gps_degrees(gps.get(2), gps.get(1)) if gps else None
    lon = _gps_degrees(gps.get(4), gps.get(3)) if gps else None
    info["gps"] = {"lat": lat, "lon": lon} if lat is not None and lon is not None else None
    return info


def _parse(taken: str | None) -> datetime | None:
    if not taken:
        return None
    try:
        return datetime.strptime(taken[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


def chronological_order(items: list[dict]) -> list[int]:
    """Indexes sorted by date taken. A photo without a date keeps its place
    right after the photo it was uploaded behind, so it isn't flung to the end."""
    keys, last = [], datetime.min
    for i, item in enumerate(items):
        taken = _parse(item.get("taken"))
        if taken:
            last = taken
        keys.append((taken or last, i))
    return [i for _, i in sorted(keys)]


def summarize(items: list[dict]) -> dict:
    dates = [_parse(i.get("taken")) for i in items]
    known = [d for d in dates if d]
    in_order = all(a <= b for a, b in zip(known, known[1:]))
    return {
        "photos": len(items),
        "with_date": len(known),
        "with_gps": sum(1 for i in items if i.get("gps")),
        "without_exif": sum(1 for i in items if not i.get("has_exif")),
        "first_taken": min(known).isoformat(sep=" ") if known else None,
        "last_taken": max(known).isoformat(sep=" ") if known else None,
        "upload_order_matches_dates": in_order if len(known) > 1 else None,
        "cameras": sorted({i["camera"] for i in items if i.get("camera")}),
    }
