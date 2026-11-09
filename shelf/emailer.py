"""Transactional email delivery for assistant go-live verification."""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class EmailDeliveryError(RuntimeError):
    """The go-live email could not be delivered."""


def resend_configured() -> bool:
    return bool(os.environ.get("RESEND_API_KEY") and os.environ.get("CORTEXMODS_FROM_EMAIL"))


def send_email(to: str, subject: str, text: str) -> None:
    """Send one plain-text email through Resend. Raises EmailDeliveryError with a safe message."""
    api_key = os.environ.get("RESEND_API_KEY")
    sender = os.environ.get("CORTEXMODS_FROM_EMAIL")
    if not api_key or not sender:
        raise EmailDeliveryError("Email delivery isn't configured.")
    request = Request(
        "https://api.resend.com/emails",
        data=json.dumps({"from": sender, "to": [to], "subject": subject, "text": text}).encode(),
        # Resend sits behind Cloudflare, which rejects urllib's default
        # "Python-urllib/x.y" User-Agent with 403 (error code 1010).
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                 "User-Agent": "cortexmods/1.0"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            if not 200 <= response.status < 300:
                raise EmailDeliveryError("The email service couldn't send the message.")
    except HTTPError:
        raise EmailDeliveryError("The email service couldn't send the message.") from None
    except URLError:
        raise EmailDeliveryError("The email service couldn't be reached. Please try again.") from None


def send_go_live_code(email: str, assistant_name: str, code: str) -> None:
    name = assistant_name or "your AI assistant"
    send_email(email, "Your Cortex Mods go-live verification code",
               f"Use this one-time code to continue setting up {name}:\n\n{code}\n\n"
               "This code expires in 10 minutes. If you didn't request it, you can ignore this email.")
