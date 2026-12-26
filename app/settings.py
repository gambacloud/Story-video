"""Settings that can be changed from the debug panel while testing, without the Heroku dashboard.

Only when SHOW_DEBUG is on, and only the names below, each with a closed list of values or a bounded range:
never keys or prices. A change is written into os.environ, where the code already reads these at call time,
so it takes effect on the next render. It is not saved: a dyno restart returns to the Heroku config vars.
"""
from __future__ import annotations

import os

from . import ai_storyboard, animate

CHOICES: dict[str, dict] = {
    "AI_MODEL": {"label": "מודל לתסריט", "values": list(ai_storyboard.PRICES), "default": ai_storyboard.DEFAULT_MODEL},
    "FAL_MODEL": {"label": "מודל להנפשה", "default": animate.DEFAULT_MODEL,
                  "values": ["minimax/h3-max-turbo/image-to-video", "minimax/h3-max/image-to-video",
                             "fal-ai/kling-video/o3/pro/image-to-video"]},
    "FAL_PROMPT_EXPANSION": {"label": "שכתוב ההנחיה ע״י המודל", "values": ["disabled", "balanced", "quality"],
                             "default": "disabled"},
    "FAL_RESOLUTION": {"label": "רזולוציית קליפ (MiniMax)", "values": ["768P", "480P", "1080P"], "default": "768P"},
    "AI_ANIMATE_MAX": {"label": "תמונות מונפשות ב'תנועה'", "range": (0, 4), "default": "2"},
    "MOMENTS_MAX_PHOTOS": {"label": "מקסימום תמונות ב'רגעים'", "range": (1, 12), "default": "10"},
    "MOMENTS_BEATS": {"label": "'רגעים': פעולות בקליף", "values": ["1", "2"], "default": "1"},
    "MOMENTS_CLIP_SECONDS": {"label": "'רגעים': שניות לקליף", "range": (4, 8), "default": "5"},
    "CONTINUOUS_MAX_PHOTOS": {"label": "מקסימום תמונות ב'רצף'", "range": (2, 10), "default": "6"},
    "CONTINUOUS_CLIP_SECONDS": {"label": "שניות לקליף ב'רצף'", "range": (2, 6), "default": "3"},
    "CONTINUOUS_SPARKLE": {"label": "'רצף': ניצוצות במעברים", "values": ["off", "on"], "default": "off"},
    "CONTINUOUS_JOIN": {"label": "'רצף': מעבר בתוך תנועה גדולה", "values": ["classic", "movement"], "default": "classic"},
}

# What Heroku set at boot, so "reset" can go back to it.
_BOOT = {name: os.environ.get(name) for name in CHOICES}


def current() -> list[dict]:
    out = []
    for name, spec in CHOICES.items():
        boot = _BOOT[name]
        value = os.environ.get(name) or spec["default"]
        out.append({"name": name, "label": spec["label"], "value": value,
                    "values": spec.get("values"), "range": spec.get("range"),
                    "changed": os.environ.get(name) != boot})
    return out


def change(name: str, value: str) -> None:
    """Set one setting for this server process. Raises ValueError for a name or value outside the lists."""
    spec = CHOICES.get(name)
    if spec is None:
        raise ValueError("הגדרה לא מוכרת")
    value = value.strip()
    if value == "":  # back to what Heroku set
        if _BOOT[name] is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = _BOOT[name]
        return
    if "values" in spec and value not in spec["values"]:
        raise ValueError("ערך לא מהרשימה")
    if "range" in spec:
        low, high = spec["range"]
        try:
            number = float(value)
        except ValueError:
            raise ValueError("צריך מספר")
        if not low <= number <= high:
            raise ValueError(f"בין {low} ל־{high}")
        value = str(int(number)) if number == int(number) else str(number)
    os.environ[name] = value
