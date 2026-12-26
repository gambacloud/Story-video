"""The storyboard: what happens to each photo and between photos.

It sits between planning and rendering. Today a few fixed rules fill it in;
later the user edits it in the page, and an AI proposes it from the photos.
The renderer only ever executes a storyboard, it never decides anything.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

MOTIONS = ("zoom_in", "zoom_out", "pan_left", "pan_right", "static")
# A short, tasteful subset of ffmpeg's xfade transitions.
# "dissolve" is left out on purpose: ffmpeg's dissolve is a random-pixel blend that reads as digital noise
# (seen in the first real run). "fade" is the soft crossfade people expect. An old board saying "dissolve" becomes "fade".
TRANSITIONS = ("fade", "slideleft", "slideright", "wipeleft", "circleopen", "zoomin")
MOODS = ("neutral", "nostalgic", "joyful")
ORIENTATIONS = ("portrait", "landscape")
STYLES = ("plain", "polaroid")   # how each moment is framed; the customer's choice, never Claude's   # 720x1280 for phones and stories, 1280x720 for a TV

MIN_SECONDS, MAX_SECONDS, DEFAULT_SECONDS = 1.5, 6.0, 2.5
MAX_CAPTION, MAX_TITLE, MAX_CLOSING, MAX_PROMPT, MAX_NOTE = 40, 60, 50, 300, 90


@dataclass
class Shot:
    photo: int                      # index into the uploaded photos, in upload order
    seconds: float = DEFAULT_SECONDS
    motion: str = "zoom_in"
    transition: str = "fade"        # into the next shot; ignored on the last one
    caption: str = ""
    animate: bool = False           # bring this photo to life with an AI video model
    prompt: str = ""                # English motion prompt for that model
    note: str = ""                  # Hebrew advice to the customer about this photo, shown in the editor only
    tags: dict = field(default_factory=dict)     # what Claude saw: people, hands, body, things (motions.py)
    options: list = field(default_factory=list)  # two animation options from the menu, best first
    choice: int = 0                              # which option the customer kept


@dataclass
class Storyboard:
    title: str = ""                 # shown over the opening photo
    closing: str = ""               # shown over the closing photo
    mood: str = "neutral"
    orientation: str = "portrait"
    style: str = "plain"
    shots: list[Shot] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


_DEFAULT_MOTIONS = ("zoom_in", "zoom_out", "pan_left", "zoom_in", "pan_right")


def default_storyboard(photo_count: int, title: str = "", mood: str = "neutral",
                      order: list[int] | None = None, orientation: str = "portrait",
                      style: str = "plain") -> Storyboard:
    order = order if order and sorted(order) == list(range(photo_count)) else list(range(photo_count))
    shots = [Shot(photo=p, motion=_DEFAULT_MOTIONS[n % len(_DEFAULT_MOTIONS)])
             for n, p in enumerate(order)]
    return Storyboard(title=title[:MAX_TITLE], mood=mood if mood in MOODS else "neutral", shots=shots,
                      orientation=orientation if orientation in ORIENTATIONS else "portrait",
                      style=style if style in STYLES else "plain")


def parse_storyboard(raw: str, photo_count: int) -> Storyboard:
    """Read a storyboard sent by the page (or, later, by an AI) and make it safe.

    Unknown values fall back to defaults instead of failing, so a sloppy AI
    proposal still renders. Photos that are missing from it are appended.
    """
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("storyboard must be an object")
    title = str(data.get("title", ""))[:MAX_TITLE]
    mood = data.get("mood") if data.get("mood") in MOODS else "neutral"
    shots: list[Shot] = []
    seen: set[int] = set()
    for item in data.get("shots", []) or []:
        if not isinstance(item, dict):
            continue
        try:
            photo = int(item.get("photo"))
        except (TypeError, ValueError):
            continue
        if not 0 <= photo < photo_count or photo in seen:
            continue
        seen.add(photo)
        try:
            seconds = float(item.get("seconds", DEFAULT_SECONDS))
        except (TypeError, ValueError):
            seconds = DEFAULT_SECONDS
        shots.append(Shot(
            photo=photo,
            seconds=min(max(seconds, MIN_SECONDS), MAX_SECONDS),
            motion=item.get("motion") if item.get("motion") in MOTIONS else "zoom_in",
            transition=item.get("transition") if item.get("transition") in TRANSITIONS else "fade",
            caption=str(item.get("caption", ""))[:MAX_CAPTION],
            animate=item.get("animate") is True and bool(str(item.get("prompt", "")).strip() or item.get("options")),
            prompt=str(item.get("prompt", "")).strip()[:MAX_PROMPT],
            note=str(item.get("note", "") or "").strip()[:MAX_NOTE],
            tags=item.get("tags") if isinstance(item.get("tags"), dict) else {},
            options=[o for o in item.get("options") or [] if isinstance(o, dict)][:2]
            if isinstance(item.get("options"), list) else [],
            choice=1 if item.get("choice") == 1 else 0,
        ))
    for photo in range(photo_count):
        if photo not in seen:
            shots.append(Shot(photo=photo, motion=_DEFAULT_MOTIONS[photo % len(_DEFAULT_MOTIONS)]))
    closing = str(data.get("closing", ""))[:MAX_CLOSING]
    orientation = data.get("orientation") if data.get("orientation") in ORIENTATIONS else "portrait"
    style = data.get("style") if data.get("style") in STYLES else "plain"
    return Storyboard(title=title, closing=closing, mood=mood, shots=shots, orientation=orientation, style=style)
