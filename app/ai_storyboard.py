"""Ask Claude to propose the storyboard.

Claude only writes JSON in the storyboard's shape; parse_storyboard then makes
it safe and the renderer executes it. Any failure falls back to the rules-based
storyboard, so a missing key or a bad answer never blocks a video.

Config vars: ANTHROPIC_API_KEY, then ANTHROPIC_API_KEY_2 ... _9 as backups
(off when none is set), AI_MODEL (default Haiku).
"""
from __future__ import annotations

import base64
import io
import json
import os
import time
from pathlib import Path

import httpx
from PIL import Image, ImageOps

from . import animate, motions
from .storyboard import MOODS, MOTIONS, TRANSITIONS, Storyboard, parse_storyboard

API_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-haiku-5-5"
PREVIEW_PX = 512          # photos are sent small: enough to see, cheap in tokens

# USD per million tokens: (input, output, long-prompt input, long-prompt output, long-prompt threshold).
# From Anthropic's pricing page, December 2026. Override with AI_PRICE_IN / AI_PRICE_OUT if prices change.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50, 0.50, 2.50, 100_000),
    "claude-sonnet-5-5": (2.00, 10.00, 2.00, 10.00, None),
    "claude-opus-5-5": (4.00, 20.00, 4.00, 20.00, None),
}


def cost_usd(model: str, input_tokens: int | None, output_tokens: int | None) -> float | None:
    if input_tokens is None or output_tokens is None:
        return None
    try:
        p_in, p_out = float(os.environ["AI_PRICE_IN"]), float(os.environ["AI_PRICE_OUT"])
    except (KeyError, ValueError):
        if model not in PRICES:
            return None
        p_in, p_out, long_in, long_out, threshold = PRICES[model]
        if threshold and input_tokens > threshold:
            p_in, p_out = long_in, long_out
    return round((input_tokens * p_in + output_tokens * p_out) / 1_000_000, 5)


SYSTEM = f"""You are the editor of a short, emotional family story video made from the customer's photos.
You do not render anything. You only write the storyboard as JSON.

Return exactly one JSON object and nothing else:
{{"title": str, "closing": str, "mood": one of {list(MOODS)},
  "shots": [{{"photo": int, "seconds": number, "motion": one of {list(MOTIONS)},
             "transition": one of {list(TRANSITIONS)}, "caption": str,
             "animate": bool, "tags": {{"people": int, "hands": bool, "body": bool, "things": [str]}},
             "options": [{{"action": str, "camera": str, "env": str}}], "prompt": str, "note": str, "why": str}}]}}

Rules:
- Use every photo exactly once. "photo" is the photo's number as given.
- Order: the photos come in the order they were taken; keep it. You may move ONE photo to the very start as the opening
  and ONE photo to the very end as the closing (for example the strongest portrait as the last image), when that tells
  the story better. Every other photo stays in its original order.
- Title: Hebrew, at most 40 characters, warm and simple. If the customer gave a title, use it exactly as written.
- The title is shown over the opening photo and "closing" over the closing photo. Choose those two photos with that in mind
  (calm areas for text help; the closing photo should feel like an ending).
- Closing: Hebrew, at most 40 characters, a warm last line in the family's voice, written for THIS story (an echo of the title, the place, the people, the last photo); never a stock phrase.
  It may draw only on the description and what is visible; no names, dates or places that weren't given. May be empty.
- Captions: Hebrew, at most 30 characters, on at most one shot in three, only where they add something (a place, a moment, a person's role such as "אמא").
  Never invent facts. Name a place only if the customer's description names it or it is an unmistakable world-famous landmark. When unsure, leave the caption empty.
- Seconds: 2 to 4. Give strong, emotional photos more time; give near-duplicates less.
- Motion: pan_left or pan_right for wide landscapes and groups; zoom_in for faces and details; zoom_out for opening a scene; static rarely.
- Transitions: mostly fade. Use at most two others in the whole video, at turning points (a new day, a new place).
- Mood: nostalgic for roots, memorial and family-history stories; joyful for celebrations; neutral otherwise.
- Animate: you will be told how many photos may be brought to life with an AI video model (it may be zero).
  Pick the ones where gentle motion adds the most feeling: one to three people, water, sky, wind, a face that can smile or turn.
  Avoid large groups, small faces, text or signs, and busy crowds: those distort.
  For each animated shot, describe the photo in "tags" and choose from the MENU below; you never write the motion
  yourself (except in continuous mode, whose note asks for a "prompt"). Leave "prompt" "" otherwise.
  "tags": "people" = how many people are clearly visible; "hands" = true only if hands are fully visible and free
  (not holding the phone, not hugging, not cut off); "body" = true if whole bodies are in frame; "things" = which of
  {list(motions.THINGS)} are really in the photo.
  "options": exactly two, best first, with DIFFERENT actions, each {{"action", "camera", "env"}}; "env" is one of ENVS
  that the photo really has, or "". Use only actions whose needs the photo meets. Pick what was most likely happening
  in that moment. Across the video, vary the first options' actions and cameras; "laugh" at most once.
  Other shots: "animate": false.
  MENU (id: what it does):
  {motions.catalog()}
- "note": advice to the customer, in simple Hebrew, at most 70 characters, ONLY when this photo will hurt the video and
  another photo would do better. Problems worth a note: the main face is hidden, turned away or very small; a large group
  (animation will distort faces); a screenshot, document or photo of a screen; a near-duplicate of another photo (say which
  number); strong blur or darkness. Say the problem and what to do, for example "פנים קטנות מדי, תמונה קרובה יותר תיראה טוב יותר".
  Most photos get "" . Never comment on how people look.
- "why": a few English words explaining your choice for that shot, for the developer."""


KEY_NAMES = ["ANTHROPIC_API_KEY"] + [f"ANTHROPIC_API_KEY_{n}" for n in range(1, 10)]
BENCH_SECONDS = 3600          # a key that failed for good is skipped for an hour
_benched: dict[str, float] = {}   # key name -> until when (names only, never key values)


def _keys() -> list[tuple[str, str]]:
    """(config var name, key) in priority order, skipping keys benched recently."""
    now = time.time()
    found = [(name, os.environ.get(name, "").strip()) for name in KEY_NAMES]
    return [(name, key) for name, key in found if key and _benched.get(name, 0) < now]


def enabled() -> bool:
    return any(os.environ.get(name, "").strip() for name in KEY_NAMES)


def _move_on(response: httpx.Response) -> tuple[bool, bool]:
    """(try the next key?, bench this key?) for a failed call."""
    code, text = response.status_code, response.text.lower()
    if code in (401, 403):                       # revoked, expired or not allowed
        return True, True
    if code == 400 and "credit" in text:         # "Your credit balance is too low"
        return True, True
    if code in (429, 500, 502, 503, 529):        # rate limit or overload: worth another key, not a bench
        return True, False
    return False, False                          # our request is wrong: another key won't help


def _preview(path: Path) -> str:
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    img.thumbnail((PREVIEW_PX, PREVIEW_PX))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


def _first_json_object(text: str) -> str:
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON in the answer")
    depth, in_str, escape = 0, False, False
    for i, ch in enumerate(text[start:], start):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    raise ValueError("unfinished JSON in the answer")


CONTINUOUS_NOTE = """MODE: continuous. The video is one unbroken take: an AI video model gets each photo as the first frame
and the NEXT photo (in your final order) as the last frame, and invents the motion between them.
Ignore the animation limit: every shot gets "animate": true and a "prompt".
- Each clip is only about 3 seconds, and its whole job is the CHANGE from this photo to the next one. A prompt that
  describes only this photo makes the model hold it and then jump, which viewers see as a cut. So every prompt has two
  halves in one English sentence: the motion that starts the move, then what it becomes, naming what is in the NEXT photo
  (in your final order), for example "the boy runs toward the camera and his jacket fills the frame, opening onto his
  grandmother laughing at the kitchen table". Carry the change with a confident camera move (push in, whip pan, pull
  back) or with something the two photos share (a person, a colour, a direction of movement).
{join}- The last shot has no next photo: its prompt is gentle motion of that photo itself, ending calmly.
- Keep people the same people; never add people, text or objects that aren't in either photo.
- "seconds" and "transition" are ignored in this mode.
"""


MOVEMENT_JOIN = """- Hide each change inside one big movement, the way an editor hides a cut: the person, or the camera, makes a
  large, quick movement that is at its strongest exactly when the picture becomes the next photo, and the next photo
  arrives while they are still moving; the movement settles into the next photo's pose. Kinds of movement: sitting up,
  standing up, turning toward the camera, stepping toward the lens, a fast push in, a whip pan. Use any kind at most
  twice in a video. Never hold still and then change.
"""


def continuous_note() -> str:
    """CONTINUOUS_JOIN=movement (test setting) adds the rule seen in another bot's video: the change happens in the
    middle of a big body or camera movement, so the eye follows the movement and misses the swap."""
    return CONTINUOUS_NOTE.replace("{join}", MOVEMENT_JOIN if os.environ.get("CONTINUOUS_JOIN", "") == "movement" else "")


def moments_note(beats: int = 1, clip_seconds: float = 5.0) -> str:
    """The moments-mode instructions. The action comes from the menu; with beats=2 the code plays the second
    option after the first, so the two options should make sense one after the other."""
    shown = max(3.5, clip_seconds - 0.5)
    pair = ("- Both options will play one after the other in the same clip: choose a pair that flows (for example "
            "a glance at the view, then a smile to the camera).\n" if beats == 2 else "")
    return ("MODE: moments. Every photo becomes its own short living clip, and ordinary soft transitions join them, so "
            "each moment breathes on its own. Ignore the animation limit: every shot gets \"animate\": true, "
            "\"tags\" and two \"options\" from the menu.\n" + pair +
            f"- \"seconds\": 3.5 to {shown:.1f}. \"transition\": fade, a soft pause between moments.\n")


def _all_animated(board: Storyboard, continuous: bool = True) -> None:
    """Continuous and moments modes: every shot is a clip. A shot Claude left without a prompt gets a safe one."""
    for n, shot in enumerate(board.shots):
        shot.animate = True
        if not shot.prompt.strip():
            if not continuous:
                continue  # motions.settle gives it menu options and the prompt
            if n == len(board.shots) - 1:
                shot.prompt = "natural motion, the camera drifts in, ending on a still frame"
            else:
                shot.prompt = "the scene moves and flows into the next moment, the camera pushes forward"


def _cap_animation(board: Storyboard, limit: int, longest: float = 4.5) -> None:
    """At most `limit` animated shots (cost is per clip), and enough screen time for a clip.
    longest: the most a shot may show of its clip (clip length minus its fade; 4.5 s for a 5 s clip)."""
    kept = 0
    for shot in board.shots:
        if shot.animate and kept < limit:
            kept += 1
            shot.seconds = min(max(shot.seconds, 3.5), longest)
        else:
            shot.animate, shot.prompt, shot.options = False, "", []


def _hybrid_order(shots: list, given: list[int], keep_order: bool) -> list:
    """Enforce the order rule whatever Claude returned: the given order (by date
    taken, or by hand), except one opening and one closing photo of Claude's choice.
    A hand-made order is the customer's call and is kept exactly."""
    by_photo = {shot.photo: shot for shot in shots}
    if keep_order or len(given) < 3:
        sequence = given
    else:
        opening, closing = shots[0].photo, shots[-1].photo
        sequence = [opening] + [p for p in given if p not in (opening, closing)] + [closing]
    return [by_photo[p] for p in sequence]


def propose(photos: list[Path], meta: list[dict], fallback: Storyboard,
            description: str, title: str, keep_order: bool = False,
            animate_max: int = 0, continuous: bool = False,
            moments: bool = False, lang: str = "he") -> tuple[Storyboard, dict]:
    """Return (storyboard, report). On any failure the fallback comes back, with the error in the report."""
    model = os.environ.get("AI_MODEL", "").strip() or DEFAULT_MODEL
    report: dict = {"model": model}
    started = time.time()
    try:
        content: list[dict] = [{"type": "text", "text": (
            f"Customer's description: {description.strip() or '(none)'}\n"
            f"Customer's title: {title.strip() or '(none, write one)'}\n"
            + ("The customer arranged the order by hand: keep it exactly.\n" if keep_order else "")
            + ("LANGUAGE: English. Write the title, closing, captions and notes in plain, warm English instead of "
               "Hebrew (the same lengths and rules). The customer reads English.\n" if lang == "en" else "")
            + f"Canvas: {fallback.orientation} ({'16:9, watched on a TV' if fallback.orientation == 'landscape' else '9:16, watched on a phone'}).\n"
            + ("Style: polaroid album. Every photo is a card with a white writing margin: you may caption up to half "
               "of the photos, at most 25 characters, like words written by hand on the back of a photo.\n"
               if fallback.style == "polaroid" and not continuous else "")
            + (continuous_note() if continuous else moments_note(animate.moments_beats(), animate.moments_seconds()) if moments else f"Photos you may animate: {animate_max}.\n")
            + "Photos follow in the suggested order. Each is introduced by its number, date taken and size.")}]
        for shot in fallback.shots:
            info = meta[shot.photo]
            taken = info.get("taken") or "unknown"
            content.append({"type": "text",
                            "text": f"Photo {shot.photo}: taken {taken}, {info.get('width')}x{info.get('height')}"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                         "data": _preview(photos[shot.photo])}})
        payload = {"model": model, "max_tokens": 4000, "system": SYSTEM,
                   "messages": [{"role": "user", "content": content}]}
        keys = _keys()
        if not keys:
            raise RuntimeError("all API keys are benched after recent failures")
        attempts: list[str] = []
        response = None
        for name, key in keys:
            response = httpx.post(API_URL, timeout=90, json=payload, headers={
                "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
            if response.status_code == 200:
                report["key"] = name
                break
            attempts.append(f"{name}: {response.status_code}")
            next_key, bench = _move_on(response)
            if bench:
                _benched[name] = time.time() + BENCH_SECONDS
            if not next_key:
                break
        if attempts:
            report["failed_keys"] = attempts
        if response is None or response.status_code != 200:
            raise RuntimeError(f"API {response.status_code if response else '?'}: "
                               f"{response.text[:300] if response else ''}")
        body = response.json()
        usage = body.get("usage", {})
        report.update(input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"))
        report["cost_usd"] = cost_usd(model, report["input_tokens"], report["output_tokens"])
        text = "".join(block.get("text", "") for block in body.get("content", []) if block.get("type") == "text")
        raw = json.loads(_first_json_object(text))
        if title.strip():
            raw["title"] = title.strip()  # the customer's own title always wins
        raw["orientation"] = fallback.orientation  # the customer's choice, not Claude's
        raw["style"] = fallback.style
        if animate_max or continuous or moments:
            report["animate_prompts"] = {str(x.get("photo")): x.get("prompt") or x.get("options")
                                         for x in raw.get("shots", []) if isinstance(x, dict) and x.get("animate")}
        board = parse_storyboard(json.dumps(raw, ensure_ascii=False), len(photos))
        board.shots = _hybrid_order(board.shots, [s.photo for s in fallback.shots], keep_order)
        if continuous:
            _all_animated(board)
        elif moments:
            _all_animated(board, continuous=False)
            _cap_animation(board, len(board.shots), animate.moments_seconds() - 0.5)  # nearly the whole clip
            motions.settle(board, animate.moments_beats())
        else:
            _cap_animation(board, animate_max)
            motions.settle(board)
        report["why"] = {str(s.get("photo")): s.get("why", "") for s in raw.get("shots", []) if isinstance(s, dict)}
        report["used"] = True
        return board, report
    except Exception as exc:  # never block the video on the AI
        report.update(used=False, error=f"{type(exc).__name__}: {str(exc)[:300]}")
        return fallback, report
    finally:
        report["seconds"] = round(time.time() - started, 1)
