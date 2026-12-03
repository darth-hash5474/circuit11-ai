"""Notifications through a retrying outbox, plus the background maintenance loop.

Emails are written to `notification_outbox` first (body encrypted), then delivered by `drain()`.
A failed send is retried with backoff (2, 4, 8, 16, 32 minutes) and marked failed after 6 tries,
so a short email-provider outage doesn't lose a handoff. Email is pluggable: `send` is any
callable (to, subject, text); tests inject a fake one.
"""
import threading
import time
from collections.abc import Callable

from .emailer import EmailDeliveryError
from .handoff import is_emergency


class Notifier:
    def __init__(self, inbox, send: Callable[[str, str, str], None] | None, site_url: Callable[[], str],
                 log=print, immediate: bool = False):
        self.inbox = inbox
        self.send = send
        self.site_url = site_url
        self.log = log
        self.immediate = immediate          # tests: deliver right away instead of waiting for the loop
        self._wake = threading.Event()

    # ---------------------------------------------------------------- what we send
    def handoff(self, wid: int, cid: str, escalation_id: int, reason: str, summary: str, business: str) -> int:
        link = f"{self.site_url()}/console#/w/{wid}/c/{cid}"
        urgent = "EMERGENCY: " if is_emergency(summary) else ""
        if reason == "custom_request":
            subject = f"{urgent}New job request T-{escalation_id}: {business}"
            body = (f"Someone sent {business}'s AI assistant a job request.\n\n{summary}\n\n"
                    f"Open ticket T-{escalation_id} to read the chat, see their contact details and reply:\n{link}\n\n"
                    "Reply within 24 hours: the ticket turns overdue after that, and you'll get one reminder.")
        else:
            subject = f"{urgent}A customer needs a person: {business}"
            body = (f"Your AI assistant handed a conversation to your team.\n\n{summary}\n\n"
                    f"Open it to read the full transcript and reply:\n{link}\n\n"
                    "The customer was told someone from the team will reply, using your business hours if set.")
        count = 0
        for email in self.inbox.reviewer_emails(wid):
            count += self.inbox.enqueue(wid, "handoff", email, subject, body, f"handoff:{escalation_id}:{email}")
        self.kick()
        return count

    def held_reminder(self, wid: int, mid: int, business: str) -> int:
        link = f"{self.site_url()}/console#/w/{wid}/held"
        count = 0
        for email in self.inbox.reviewer_emails(wid):
            count += self.inbox.enqueue(wid, "held_reminder", email, f"A reply is waiting for approval: {business}",
                                        f"An AI-drafted reply has been waiting for review longer than your reminder "
                                        f"time.\n\nApprove, edit, or reject it here:\n{link}",
                                        f"held:{mid}:{email}")
        self.kick()
        return count

    def ticket_overdue(self, wid: int, ticket: dict, business: str) -> int:
        link = f"{self.site_url()}/console#/w/{wid}/tickets"
        return self.owner_notice(
            wid, f"Ticket {ticket['number']} is past its 24-hour reply time: {business}",
            f"Nobody has replied to ticket {ticket['number']} yet.\n\n{ticket['summary']}\n\nOpen your tickets:\n{link}",
            f"ticket-overdue:{ticket['id']}")

    def customer_reply(self, wid: int, cid: str, contact: str | None, text: str, business: str,
                       message_id: int) -> bool:
        """Email a team reply (or approved draft) to a customer who gave an email address with consent."""
        if not contact or "@" not in contact:
            return False
        body = (f"{text}\n\n-- \nThis is a reply from {business} about your conversation with their website "
                "assistant. You gave this address so they could get back to you. To have your details removed, "
                "reply and ask.")
        queued = self.inbox.enqueue(wid, "customer_reply", contact, f"Reply from {business}", body,
                                    f"customer_reply:{message_id}")
        if queued:
            self.inbox.mark_delivered(message_id)
        self.kick()
        return queued

    def owner_notice(self, wid: int, subject: str, body: str, dedupe_key: str) -> int:
        count = 0
        for email in self.inbox.reviewer_emails(wid):
            count += self.inbox.enqueue(wid, "notice", email, subject, body, f"{dedupe_key}:{email}")
        self.kick()
        return count

    # ---------------------------------------------------------------- delivery
    def kick(self) -> None:
        if self.immediate:
            self.drain()
        else:
            self._wake.set()

    def drain(self) -> int:
        if self.send is None:
            return 0
        sent = 0
        for item in self.inbox.due_notifications():
            try:
                self.send(item["recipient"], item["subject"], item["body"])
            except EmailDeliveryError as exc:
                self.inbox.notification_failed(item["id"], str(exc))
                continue
            except Exception as exc:          # never let one bad email stop the rest
                self.inbox.notification_failed(item["id"], type(exc).__name__)
                continue
            self.inbox.notification_sent(item["id"])
            sent += 1
        return sent

    def wait(self, timeout: float) -> None:
        self._wake.wait(timeout)
        self._wake.clear()


class Maintenance:
    """One daemon thread: deliver email every ~30 s; hourly retention, reminders, billing grace; eval reruns."""

    def __init__(self, notifier: Notifier, jobs: dict[str, tuple[float, Callable[[], None]]], log=print):
        self.notifier = notifier
        self.jobs = jobs                    # name -> (interval seconds, function)
        self.log = log
        self._last: dict[str, float] = {}
        self._thread: threading.Thread | None = None

    def run_due(self, now: float | None = None) -> list[str]:
        now = now or time.time()
        ran = []
        for name, (interval, job) in self.jobs.items():
            if now - self._last.get(name, 0) >= interval:
                self._last[name] = now
                try:
                    job()
                    ran.append(name)
                except Exception as exc:
                    self.log(f"maintenance job {name} failed: {type(exc).__name__}")
        return ran

    def start(self) -> None:
        if self._thread:
            return

        def loop():
            time.sleep(5)
            while True:
                try:
                    self.notifier.drain()
                except Exception as exc:
                    self.log(f"outbox drain failed: {type(exc).__name__}")
                self.run_due()
                self.notifier.wait(30)
        self._thread = threading.Thread(target=loop, name="maintenance", daemon=True)
        self._thread.start()
