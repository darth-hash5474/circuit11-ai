"""Transactional email delivery for assistant go-live verification."""
import json
import logging
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .email_html import render_html

log = logging.getLogger("deskflyai.access")   # same stream as the request log, so `fly logs` shows why a send failed


class EmailDeliveryError(RuntimeError):
    """The go-live email could not be delivered."""


def resend_configured() -> bool:
    return bool(os.environ.get("RESEND_API_KEY") and os.environ.get("DESKFLYAI_FROM_EMAIL"))


def send_email(to: str, subject: str, text: str, html: str | None = None) -> None:
    """Send one email through Resend: the plain text, plus a branded HTML version of it. Raises EmailDeliveryError with a safe message."""
    api_key = os.environ.get("RESEND_API_KEY")
    sender = os.environ.get("DESKFLYAI_FROM_EMAIL")
    if not api_key or not sender:
        raise EmailDeliveryError("Email delivery isn't configured.")
    request = Request(
        "https://api.resend.com/emails",
        data=json.dumps({"from": sender, "to": [to], "subject": subject, "text": text,
                          "html": html or render_html(subject, text)}).encode(),
        # Resend sits behind Cloudflare, which rejects urllib's default
        # "Python-urllib/x.y" User-Agent with 403 (error code 1010).
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                 "User-Agent": "deskflyai/1.0"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            if not 200 <= response.status < 300:
                raise EmailDeliveryError("The email service couldn't send the message.")
    except HTTPError as exc:
        try:
            detail = json.loads(exc.read()[:2000]).get("message", "")[:300]   # Resend's own reason: describes the request, never the key
        except Exception:   # noqa: BLE001
            detail = ""
        log.error("EMAIL SEND FAILED status=%s sender=%s resend said: %s", exc.code, sender, detail)
        raise EmailDeliveryError("The email service couldn't send the message.") from None
    except URLError as exc:
        log.error("EMAIL SEND FAILED %s", type(exc.reason).__name__)
        raise EmailDeliveryError("The email service couldn't be reached. Please try again.") from None


def send_go_live_code(email: str, assistant_name: str, code: str, link: str = "") -> None:
    name = assistant_name or "your AI assistant"
    subject = "Your Circuit11 AI go-live verification code"
    opener = f"Your Circuit11 AI verification code is {code}. Use it to confirm that you want {name} talking to real customers."
    tail = "This code and link expire in 10 minutes. If you didn't request it, you can ignore this email."
    text = (f"{opener}\n\nOpen this link to confirm:\n{link}\n\nOr paste this one-time code into Circuit11 AI:\n\n{code}\n\n{tail}"
            if link else f"Use this one-time code to continue setting up {name}:\n\n{code}\n\n{tail}")
    send_email(email, subject, text,
               html=render_html(subject, f"{opener}\n\n{code}\n\n{tail}", code=code,
                                button=("Confirm and put it online", link) if link else None))
