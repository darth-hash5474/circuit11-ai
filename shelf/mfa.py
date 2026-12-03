"""Authenticator-app codes (TOTP, RFC 6238) and one-time recovery codes.

Standard library only, so there is no new dependency to review. Works with Google Authenticator,
Authy, 1Password, Microsoft Authenticator and any other app that reads a Base32 secret.

This module only does the maths. Storage, throttling and the session unlock live in accounts.py.
"""
import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
from urllib.parse import quote

ISSUER = "Circuit11 AI"
PERIOD_S = 30
DIGITS = 6
DRIFT_STEPS = 1              # accept the step before and after, for clock drift between phone and server
RECOVERY_CODE_COUNT = 8


def new_secret() -> str:
    """160 bits, Base32 without padding (what authenticator apps expect)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    number = (struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS
    return str(number).zfill(DIGITS)


def code_at(secret: str, now: float | None = None) -> str:
    """The code that is valid right now. The server never needs this to log anyone in; tests do."""
    return _hotp(secret, int((time.time() if now is None else now) // PERIOD_S))


def match(secret: str, code: str, now: float | None = None, after_step: int = 0) -> int | None:
    """Return the time step this code belongs to, or None if it is wrong.

    Steps at or before `after_step` are refused, so a code that was already used (or one older
    than the last used code) can't be replayed within its 30-second life."""
    code = re.sub(r"\s", "", code or "")
    if not re.fullmatch(r"\d{%d}" % DIGITS, code):
        return None
    current = int((time.time() if now is None else now) // PERIOD_S)
    found = None
    try:
        for step in range(current - DRIFT_STEPS, current + DRIFT_STEPS + 1):
            # Check every step so the time taken doesn't reveal which one matched.
            if hmac.compare_digest(_hotp(secret, step), code) and step > after_step:
                found = step
    except ValueError:
        return None      # the stored secret can't be read (for example its encryption key is gone)
    return found


def provisioning_uri(secret: str, account: str) -> str:
    """The otpauth:// link an authenticator app understands (also what a QR code would hold)."""
    label = quote(f"{ISSUER}:{account}", safe="")
    return (f"otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER, safe='')}"
            f"&algorithm=SHA1&digits={DIGITS}&period={PERIOD_S}")


# --------------------------------------------------------------------------- recovery codes
def new_recovery_codes() -> list[str]:
    """Eight single-use codes like 'a1b2c3-d4e5f6', shown to the person once."""
    codes = []
    while len(codes) < RECOVERY_CODE_COUNT:
        raw = secrets.token_hex(6)
        code = f"{raw[:6]}-{raw[6:]}"
        if code not in codes:
            codes.append(code)
    return codes


def normalize_recovery(code: str) -> str | None:
    """Lower-case, dashes and spaces removed; None if it can't be a recovery code."""
    cleaned = re.sub(r"[\s-]", "", (code or "").lower())
    return cleaned if re.fullmatch(r"[0-9a-f]{12}", cleaned) else None


def hash_recovery(code: str) -> str | None:
    cleaned = normalize_recovery(code)
    return hashlib.sha256(cleaned.encode()).hexdigest() if cleaned else None
