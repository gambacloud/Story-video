"""Sign-in with Google, as a gate in front of the app.

Off unless both GOOGLE_CLIENT_ID and SESSION_SECRET are set: then the site works as before, open to anyone.
When on, the page shows only a "sign in with Google" button. Google's button hands the page a signed ID token;
the server checks it with Google (tokeninfo), and keeps the email in a cookie signed with SESSION_SECRET
(HMAC, standard library only), valid 30 days. ALLOWED_EMAILS, if set, limits who may enter (the pilot list).
ADMIN_EMAILS (default: the first allowed email) are the only ones who see the debug panel and test settings.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time

import httpx

COOKIE = "sv_session"
MAX_AGE = 30 * 24 * 3600
TOKENINFO = "https://oauth2.googleapis.com/tokeninfo"


def _emails(var: str) -> list[str]:
    return [e.strip().lower() for e in os.environ.get(var, "").split(",") if e.strip()]


def client_id() -> str:
    return os.environ.get("GOOGLE_CLIENT_ID", "").strip()


def _secret() -> bytes:
    return os.environ.get("SESSION_SECRET", "").strip().encode()


def enabled() -> bool:
    return bool(client_id() and _secret())


def allowed(email: str) -> bool:
    names = _emails("ALLOWED_EMAILS")
    return not names or email.lower() in names


def is_admin(email: str | None) -> bool:
    if not enabled():
        return True  # no gate: the debug switch alone decides, as before
    if not email:
        return False
    admins = _emails("ADMIN_EMAILS") or _emails("ALLOWED_EMAILS")[:1]
    return email.lower() in admins


def verify_google(credential: str) -> str:
    """Check Google's ID token and return the email. Raises ValueError with a Hebrew message."""
    try:
        r = httpx.get(TOKENINFO, params={"id_token": credential}, timeout=10)
    except httpx.HTTPError:
        raise ValueError("לא הצלחנו לבדוק מול Google, נסו שוב")
    if r.status_code != 200:
        raise ValueError("הכניסה עם Google לא אושרה")
    info = r.json()
    if info.get("aud") != client_id() or info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise ValueError("הכניסה עם Google לא אושרה")
    if str(info.get("email_verified")).lower() != "true" or not info.get("email"):
        raise ValueError("צריך חשבון Google עם מייל מאומת")
    if int(info.get("exp", 0)) < time.time():
        raise ValueError("פג תוקף הכניסה, נסו שוב")
    return str(info["email"]).lower()


def _sign(payload: bytes) -> str:
    return base64.urlsafe_b64encode(hmac.new(_secret(), payload, hashlib.sha256).digest()).decode().rstrip("=")


def make_cookie(email: str) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"e": email, "x": int(time.time()) + MAX_AGE}).encode())
    return payload.decode().rstrip("=") + "." + _sign(payload.rstrip(b"="))


def read_cookie(value: str | None) -> str | None:
    """The signed-in email, or None for a missing, forged or expired cookie."""
    if not value or "." not in value or not enabled():
        return None
    payload, sig = value.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(payload.encode())):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return None
    if data.get("x", 0) < time.time() or not allowed(data.get("e", "")):
        return None  # expired, or taken off the allowed list since
    return data["e"]
