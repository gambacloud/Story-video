"""The animation menu: the only way a customer chooses how a photo comes to life.

No free text reaches the video model from the customer. Claude tags each animated photo (who and what is in it)
and proposes two options from this menu, best first; the page shows them as two buttons in Hebrew or English;
the code writes the English prompt from the chosen option. What we learned lives here once, for every video:
strong verbs, one action, no "gentle", and hands that stay put unless they are visible and free.

An option is {"action": id, "camera": id, "env": id or ""}. Tags are
{"people": int, "hands": bool (hands visible and free), "body": bool (whole body in frame), "things": [ids]}.
Add or remove a line below to change the menu; nothing else needs to change.
"""
from __future__ import annotations

from .storyboard import Shot, Storyboard

HANDS_STILL = "hands and arms stay where they are"

# id: (Hebrew, English, prompt, needs). needs: "2" two or more people, "hands", "body", or a thing id.
ACTIONS: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "smile":   ("חיוך גדול למצלמה", "A big smile to the camera",
                "turns toward the camera with a wide, warm smile", ()),
    "look":    ("מבט אחד לשני", "Looking at each other",
                "they turn to look at each other and smile", ("2",)),
    "laugh":   ("צחוק", "Laughing", "bursts out laughing", ()),
    "lean":    ("ראש אל ראש", "Heads together", "they lean their heads together, eyes crinkling", ("2",)),
    "rest":    ("ראש על הכתף", "Head on a shoulder", "one rests their head on the other's shoulder", ("2",)),
    "kiss":    ("נשיקה על הלחי", "A kiss on the cheek", "one leans in and kisses the other on the cheek", ("2",)),
    "wink":    ("קריצה", "A wink", "winks at the camera with a grin", ()),
    "view":    ("מבט אל הנוף וחזרה", "A glance at the view", "glances out at the view, then back to the camera", ()),
    "sky":     ("מבט לשמיים", "Looking up at the sky", "looks up at the sky, eyes closing in the sunlight", ()),
    "breathe": ("נשימה עמוקה", "A deep breath", "closes their eyes and takes a deep breath of fresh air", ()),
    "walk":    ("הולכים לעבר המצלמה", "Walking toward the camera", "walks toward the camera", ("body",)),
    "candles": ("מכבים נרות", "Blowing out candles", "leans in and blows out the candles on the cake", ("cake",)),
    "wave":    ("מנופפים לשלום", "Waving hello", "waves at the camera", ("hands",)),
    "toast":   ("מרימים כוסית", "Raising a glass", "raise their glasses in a toast", ("hands", "glass")),
    "scene":   ("רק הסביבה זזה", "Only the scene moves", "", ()),
}
ONCE = {"laugh"}            # at most once in a video: a whole video of laughter was the first complaint
CAMERAS: dict[str, tuple[str, str, str]] = {
    "in":    ("המצלמה מתקרבת", "the camera moves in", "the camera pushes in"),
    "out":   ("המצלמה מתרחקת", "the camera pulls back", "the camera pulls back to reveal the scene"),
    "orbit": ("המצלמה מקיפה", "the camera circles", "the camera orbits around them"),
    "up":    ("המצלמה עולה", "the camera rises", "the camera cranes up"),
    "side":  ("המצלמה זזה הצידה", "the camera drifts sideways", "the camera drifts sideways"),
    "still": ("המצלמה במקום", "the camera holds still", "the camera holds steady"),
}
# Life around the people, never shown to the customer: Claude adds one when the photo has it.
ENVS: dict[str, str] = {
    "wind": "wind moves hair and clothes", "water": "waves roll and the water sparkles",
    "lights": "city lights flicker on", "sunset": "warm sunset light shifts across the scene",
    "smoke": "steam and smoke drift up", "trees": "leaves sway in the breeze", "crowd": "people walk by behind them",
}
THINGS = ("water", "cake", "glass", "view", "sky", "lights", "smoke", "trees", "crowd")


def catalog() -> str:
    """The menu, written for Claude's instructions."""
    acts = "; ".join(f"{k}: {v[2] or 'no action, only the scene and camera'}"
                     + (f" (needs {', '.join(v[3])})" if v[3] else "") for k, v in ACTIONS.items())
    cams = "; ".join(f"{k}: {v[2]}" for k, v in CAMERAS.items())
    envs = "; ".join(f"{k}: {v}" for k, v in ENVS.items())
    return f"ACTIONS {acts}.\nCAMERAS {cams}.\nENVS {envs}."


def clean_tags(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    try:
        people = max(0, min(int(raw.get("people", 1)), 30))
    except (TypeError, ValueError):
        people = 1
    things = [t for t in (raw.get("things") or []) if t in THINGS] if isinstance(raw.get("things"), list) else []
    return {"people": people, "hands": raw.get("hands") is True, "body": raw.get("body") is True, "things": things}


def allowed(action: str, tags: dict) -> bool:
    if action not in ACTIONS:
        return False
    for need in ACTIONS[action][3]:
        if need == "2" and tags["people"] < 2:
            return False
        if need == "hands" and not tags["hands"]:
            return False
        if need == "body" and not tags["body"]:
            return False
        if need in THINGS and need not in tags["things"]:
            return False
    if tags["people"] == 0 and action not in ("scene",):
        return False
    return True


def clean_option(raw, tags: dict) -> dict | None:
    if not isinstance(raw, dict) or not allowed(str(raw.get("action")), tags):
        return None
    camera = raw.get("camera") if raw.get("camera") in CAMERAS else "in"
    env = raw.get("env") if raw.get("env") in ENVS else ""
    return {"action": raw["action"], "camera": camera, "env": env}


def label(option: dict, lang: str = "he") -> str:
    a, c = ACTIONS[option["action"]], CAMERAS[option["camera"]]
    return f"{a[0]}, {c[0]}" if lang == "he" else f"{a[1]}, {c[1]}"


def prompt(option: dict, tags: dict, then: dict | None = None) -> str:
    """The English sentence for the video model. `then`: a second action, for the two-beat experiment."""
    parts = []
    act = ACTIONS[option["action"]][2]
    if act:
        parts.append(act + (f", then {ACTIONS[then['action']][2]}" if then and ACTIONS[then["action"]][2] else ""))
    if option["env"]:
        parts.append(ENVS[option["env"]])
    parts.append(CAMERAS[option["camera"]][2])
    if not tags["hands"] and tags["people"]:
        parts.append(HANDS_STILL)
    text = ", ".join(parts)
    return text[0].upper() + text[1:] + "."


def _fallbacks(tags: dict) -> list[dict]:
    order = ("smile", "look", "view", "sky", "breathe", "lean", "wink", "scene")
    env = next((e for e in ("water", "trees", "lights", "smoke", "crowd") if e in tags["things"]), "")
    cams = ("in", "out", "side", "orbit")
    return [{"action": a, "camera": cams[n % len(cams)], "env": env}
            for n, a in enumerate(x for x in order if allowed(x, tags))]


def settle(board: Storyboard, beats: int = 1) -> None:  # not for continuous mode: its prompts are photo-to-photo
    """Make every animated shot's two options valid for its photo and varied across the video, then write the
    prompt of the chosen one. Runs after Claude and again before animating the customer's edited script."""
    used: set[str] = set()
    for shot in board.shots:
        if not shot.animate:
            continue
        tags = clean_tags(shot.tags)
        shot.tags = tags
        options = [o for o in (clean_option(x, tags) for x in shot.options) if o]
        for extra in _fallbacks(tags):          # fill up to two, different actions
            if len(options) >= 2:
                break
            if all(extra["action"] != o["action"] for o in options):
                options.append(extra)
        options = options[:2] or _fallbacks(tags)[:1]
        # the first option should not repeat an action already used in this video (nor a second laugh)
        if options[0]["action"] in used or (options[0]["action"] in ONCE and used & ONCE):
            swap = next((i for i, o in enumerate(options[1:], 1) if o["action"] not in used), None)
            if swap is not None:
                options[0], options[swap] = options[swap], options[0]
        shot.options = options
        shot.choice = shot.choice if shot.choice in (0, 1) and shot.choice < len(options) else 0
        chosen = options[shot.choice]
        used.add(chosen["action"])
        other = options[1 - shot.choice] if beats == 2 and len(options) == 2 else None
        shot.prompt = prompt(chosen, tags, other)


__all__ = ["ACTIONS", "CAMERAS", "ENVS", "catalog", "clean_tags", "label", "settle"]
_ = Shot  # the shot fields this module fills: tags, options, choice, prompt
