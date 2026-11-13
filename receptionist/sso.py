"""Sign-in through the circuit11.com dashboard.

You sign in there (emailed code + access key), open the receptionist tool, and arrive here with a signed token that is
good for 60 seconds and one use. We check it, then start our own session for at most 8 hours (and never past the day
the access key expires). There is no password in this app at all."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from .db import Db

COOKIE = "receptionist_session"
MAX_SESSION_S = 8 * 3600


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _mac(secret: str, body: str) -> bytes:
    return hmac.new(secret.encode(), f"devforge-sso-v1.{body}".encode(), hashlib.sha256).digest()


def verify_token(token: str, secret: str, audience: str, operator_email: str, db: Db, now: float | None = None) -> dict | None:
    """Returns the claims if the token is genuine, meant for this app, unexpired, for the operator, and unused."""
    now = now or time.time()
    try:
        body, sig = token.split(".")
        if not hmac.compare_digest(_b64d(sig), _mac(secret, body)):
            return None
        claims = json.loads(_b64d(body))
        if claims.get("aud") != audience or claims.get("iss") != "circuit11.com":
            return None
        if float(claims["exp"]) < now or float(claims["iat"]) > now + 30:
            return None
        if str(claims.get("sub", "")).lower() != operator_email.lower() or not operator_email:
            return None
        if not db.use_sso_token(str(claims["jti"]), float(claims["exp"]), now):     # each token works once
            return None
        return claims
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None


def make_session(secret: str, email: str, sx: float, now: float | None = None) -> tuple[str, int]:
    """A signed session cookie. Returns (cookie value, seconds it lasts)."""
    now = now or time.time()
    expires = min(now + MAX_SESSION_S, float(sx))
    body = _b64e(json.dumps({"sub": email.lower(), "exp": int(expires)}).encode())
    key = hashlib.sha256(f"session:{secret}".encode()).hexdigest()
    return f"{body}.{_b64e(hmac.new(key.encode(), body.encode(), hashlib.sha256).digest())}", max(0, int(expires - now))


def read_session(cookie: str | None, secret: str, operator_email: str, now: float | None = None) -> str | None:
    """The signed-in email, or None if the cookie is missing, forged, expired or for someone else."""
    if not cookie or not secret:
        return None
    now = now or time.time()
    try:
        body, sig = cookie.split(".")
        key = hashlib.sha256(f"session:{secret}".encode()).hexdigest()
        if not hmac.compare_digest(_b64d(sig), hmac.new(key.encode(), body.encode(), hashlib.sha256).digest()):
            return None
        claims = json.loads(_b64d(body))
        if float(claims["exp"]) < now or claims["sub"] != operator_email.lower():
            return None
        return claims["sub"]
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
