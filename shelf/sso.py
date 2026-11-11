"""Staff sign-in through the devforgeict.com dashboard.

The operator signs in there (emailed code + access key) and clicks "Open DeskFlyAI". They arrive here with a signed
token that is good for 60 seconds and one use. We check it and start a normal session for the operator. No password
and no authenticator app are involved for staff: the email code plus the rotating access key are the two factors.
The contract mirrors devforgeict `server/sso.ts` (and the outreach tool's `sso.py`)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(secret: str, body: str) -> bytes:
    return hmac.new(secret.encode(), f"devforge-sso-v1.{body}".encode(), hashlib.sha256).digest()


def check_token(token: str, secret: str, audience: str, operator_email: str, now: float | None = None) -> dict | None:
    """The claims if the token is genuine, meant for this app, unexpired and for the operator; else None.
    Single use is enforced separately (Store.use_sso_token), after this passes."""
    now = now or time.time()
    if not secret or not operator_email:
        return None
    try:
        body, sig = token.split(".")
        if not hmac.compare_digest(_b64d(sig), _mac(secret, body)):
            return None
        claims = json.loads(_b64d(body))
        if claims.get("aud") != audience or claims.get("iss") != "devforgeict.com":
            return None
        if float(claims["exp"]) < now or float(claims["iat"]) > now + 30:
            return None
        if str(claims.get("sub", "")).strip().lower() != operator_email.strip().lower():
            return None
        float(claims["sx"]), str(claims["jti"])
        return claims
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
