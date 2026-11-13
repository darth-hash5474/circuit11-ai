"""Sends the owner a message a visitor left. One email through Resend; raises MailError with a safe message."""
from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .config import Config


class MailError(RuntimeError):
    pass


def send(cfg: Config, to: str, subject: str, text: str, reply_to: str | None = None) -> None:
    if not cfg.resend_key or not cfg.from_email:
        raise MailError("Email isn't set up.")
    body = {"from": cfg.from_email, "to": [to], "subject": subject, "text": text}
    if reply_to:
        body["reply_to"] = reply_to
    request = Request("https://api.resend.com/emails", data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {cfg.resend_key}", "Content-Type": "application/json", "User-Agent": "circuit11-receptionist/1.0"})
    try:
        with urlopen(request, timeout=10) as response:
            if not 200 <= response.status < 300:
                raise MailError("The email service couldn't send the message.")
    except HTTPError:
        raise MailError("The email service couldn't send the message.") from None
    except URLError:
        raise MailError("The email service couldn't be reached.") from None
