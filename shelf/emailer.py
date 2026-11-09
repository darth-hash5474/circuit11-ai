"""Transactional email delivery for assistant go-live verification."""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class EmailDeliveryError(RuntimeError):
    """The go-live email could not be delivered."""


def resend_configured() -> bool:
    return bool(os.environ.get("RESEND_API_KEY") and os.environ.get("CORTEXMODS_FROM_EMAIL"))


def send_go_live_code(email: str, assistant_name: str, code: str) -> None:
    api_key = os.environ.get("RESEND_API_KEY")
    sender = os.environ.get("CORTEXMODS_FROM_EMAIL")
    if not api_key or not sender:
        raise EmailDeliveryError("Email delivery isn't configured.")
    name = assistant_name or "your AI assistant"
    payload = {
        "from": sender,
        "to": [email],
        "subject": "Your Cortex Mods go-live verification code",
        "text": (
            f"Use this one-time code to continue setting up {name}:\n\n"
            f"{code}\n\nThis code expires in 10 minutes. If you didn't request it, you can ignore this email."
        ),
    }
    request = Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            if not 200 <= response.status < 300:
                raise EmailDeliveryError("The email service couldn't send the verification code.")
    except HTTPError:
        raise EmailDeliveryError("The email service couldn't send the verification code.") from None
    except URLError:
        raise EmailDeliveryError("The email service couldn't be reached. Please try again.") from None
