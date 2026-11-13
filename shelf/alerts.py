"""Email the operator when something breaks, without flooding their inbox.

Used for unexpected server errors (the kind that only showed up in a terminal before) and for the
whole-service daily AI budget running out. Each kind of problem is emailed at most once an hour,
and at most MAX_PER_DAY alerts go out per day. Alerts never include passwords, cookies, or
request bodies, only where the error happened and the stack trace.
"""
import threading
import time
import traceback
from typing import Callable

MAX_PER_DAY = 12
QUIET_S = 3600


class Alerts:
    def __init__(self, send: Callable[[str, str], None] | None, log=print, background: bool = True):
        self.send = send                    # (subject, text) -> None, or None when email isn't set up
        self.log = log
        self.background = background
        self._last: dict[str, float] = {}
        self._sent_today: list[float] = []
        self._lock = threading.Lock()

    def _should_send(self, key: str, now: float) -> bool:
        with self._lock:
            self._sent_today = [t for t in self._sent_today if now - t < 86400]
            if now - self._last.get(key, 0) < QUIET_S or len(self._sent_today) >= MAX_PER_DAY:
                return False
            self._last[key] = now
            self._sent_today.append(now)
            return True

    def notify(self, key: str, subject: str, text: str) -> bool:
        """Send one alert unless the same kind went out within the hour. Returns True if it was sent."""
        self.log(f"ALERT {subject}")
        if self.send is None or not self._should_send(key, time.time()):
            return False

        def deliver():
            try:
                self.send(f"[Circuit11 AI] {subject}", text)
            except Exception as exc:   # an alert failing must never cause another error
                self.log(f"alert email failed: {exc!r}")
        if self.background:
            threading.Thread(target=deliver, name="alert-email", daemon=True).start()
        else:
            deliver()
        return True

    def server_error(self, method: str, path: str, exc: BaseException) -> bool:
        where = f"{type(exc).__name__} at {method} {path}"
        trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-6000:]
        return self.notify(f"error:{where}", f"Server error: {where}",
                           f"A request failed with an unexpected error.\n\nWhere: {method} {path}\n"
                           f"Error: {type(exc).__name__}: {str(exc)[:500]}\n\n{trace}\n\n"
                           "Customers saw a generic 'something went wrong' message. Similar errors won't be emailed "
                           "again for an hour; check the Fly logs (fly logs) for the full picture.")
