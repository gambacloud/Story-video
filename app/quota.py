"""Daily limit on animated videos per signed-in person (the pilot: DAILY_ANIMATED, default 2; admins have none).

Counted in Upstash Redis when UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN are set, so the count survives
restarts and deploys. Without them it is counted in memory, and every restart (at least daily on Heroku, and every
push) starts the count again: fine for a few invited friends, not for strangers.
A video counts when its animation starts, because that is when fal starts charging.
"""
from __future__ import annotations

import os
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

PREFIX = "story-video:animated"   # keys can share a Redis database with other projects
_memory: dict[str, int] = {}
_lock = threading.Lock()


def limit() -> int:
    try:
        return max(0, int(os.environ.get("DAILY_ANIMATED", "2")))
    except ValueError:
        return 2


def _key(email: str) -> str:
    day = datetime.now(ZoneInfo("Asia/Jerusalem")).strftime("%Y-%m-%d")  # the day turns at midnight in Israel
    return f"{PREFIX}:{day}:{email.lower()}"


def _redis(*command: str):
    url = os.environ.get("UPSTASH_REDIS_REST_URL", "").strip().rstrip("/")
    token = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "").strip()
    if not (url and token):
        return None
    r = httpx.post(url, json=list(command), headers={"Authorization": f"Bearer {token}"}, timeout=5)
    r.raise_for_status()
    return r.json().get("result")


def store() -> str:
    return "upstash" if os.environ.get("UPSTASH_REDIS_REST_URL") and os.environ.get("UPSTASH_REDIS_REST_TOKEN") else "memory"


def used(email: str) -> int:
    key = _key(email)
    try:
        value = _redis("GET", key)
        if value is not None or store() == "upstash":
            return int(value or 0)
    except httpx.HTTPError:
        pass  # Redis unreachable: fall back to this process's count rather than block the customer
    with _lock:
        return _memory.get(key, 0)


def take(email: str) -> bool:
    """Count one animated video if the person still has one today. False when the day's limit is used."""
    key = _key(email)
    try:
        if store() == "upstash":
            count = int(_redis("INCR", key))
            if count == 1:
                _redis("EXPIRE", key, str(2 * 24 * 3600))
            if count > limit():
                _redis("DECR", key)
                return False
            return True
    except httpx.HTTPError:
        pass
    with _lock:
        if _memory.get(key, 0) >= limit():
            return False
        _memory[key] = _memory.get(key, 0) + 1
        return True
