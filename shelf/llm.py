"""Claude access for the Tech and the Demo Booth, with a fail-closed daily spend cap.

Anyone visiting the workshop can talk to the Tech and play with the Demo Booth, and every
message costs API money. So:
  * every call checks a daily budget BEFORE calling and records the real cost AFTER
    (SQLite, survives restarts, resets at midnight UTC)
  * no API key, or budget spent -> LLMError; the web layer shows a friendly fallback

Config (environment):
  ANTHROPIC_API_KEY             required for real AI
  CORTEXMODS_MODEL              default claude-opus-5-5
  CORTEXMODS_DAILY_BUDGET_USD   default 3.00
  CORTEXMODS_DATA_DIR           where spend.db lives (default ./data)
"""
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol, TypeVar

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
T = TypeVar("T", bound=BaseModel)

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# USD per million tokens (input, output), Anthropic first-party prices as of 2026-10.
PRICES = {
    "claude-fable-5-1": (10.0, 50.0), "claude-opus-5-5": (4.0, 20.0), "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
}
UNKNOWN_PRICE = max(PRICES.values())  # never undercount a model we don't know


class LLMError(RuntimeError):
    """A model call failed or was refused; message is safe to show (never contains the key)."""


class BudgetExceeded(LLMError):
    pass


def call_cost(model: str, usage) -> float:
    inp, out = PRICES.get(model, UNKNOWN_PRICE)
    g = lambda name: getattr(usage, name, 0) or 0  # noqa: E731
    return (g("input_tokens") * inp + g("cache_creation_input_tokens") * inp * 1.25
            + g("cache_read_input_tokens") * inp * 0.1 + g("output_tokens") * out) / 1_000_000


class SpendLedger:
    def __init__(self, path: Path, daily_limit_usd: float, today=None):
        self.path, self.limit = Path(path), daily_limit_usd
        self.today = today or (lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS spend (day TEXT PRIMARY KEY, usd REAL NOT NULL, calls INTEGER NOT NULL)")

    @classmethod
    def from_env(cls) -> "SpendLedger":
        data = Path(os.environ.get("CORTEXMODS_DATA_DIR") or ROOT / "data")
        return cls(data / "spend.db", float(os.environ.get("CORTEXMODS_DAILY_BUDGET_USD") or 3.0))

    def _conn(self):
        return sqlite3.connect(self.path, timeout=10, isolation_level=None)

    def spent_today(self) -> float:
        with self._conn() as c:
            row = c.execute("SELECT usd FROM spend WHERE day = ?", (self.today(),)).fetchone()
        return row[0] if row else 0.0

    def check(self, reserve_usd: float = 0.0) -> None:
        spent = self.spent_today()
        if spent >= self.limit or spent + reserve_usd > self.limit:
            raise BudgetExceeded("today's AI budget is used up")

    def record(self, usd: float) -> None:
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO spend (day, usd, calls) VALUES (?, ?, 1) "
                      "ON CONFLICT(day) DO UPDATE SET usd = usd + excluded.usd, calls = calls + 1", (self.today(), usd))


class LLM(Protocol):
    def ask(self, system: str, messages: list[dict], output_format: type[T]) -> T: ...


class ClaudeLLM:
    def __init__(self, budget: SpendLedger, model: str | None = None, effort: str = "low", client=None):
        import anthropic  # reads ANTHROPIC_API_KEY from the environment; never logged

        self._a = anthropic
        self.model = model or os.environ.get("CORTEXMODS_MODEL") or DEFAULT_MODEL
        self.effort = effort  # low keeps chat snappy and cheap
        self.budget = budget
        self.client = client or anthropic.Anthropic(timeout=60.0, max_retries=2)

    def ask(self, system: str, messages: list[dict], output_format: type[T]) -> T:
        a = self._a
        self.budget.check()
        try:
            resp = self.client.beta.messages.parse(
                model=self.model, max_tokens=4000, system=system, messages=messages,
                output_format=output_format, output_config={"effort": self.effort},
                betas=[FALLBACK_BETA], fallbacks="default",
            )
        except a.AuthenticationError:
            raise LLMError("the AI key is missing or invalid") from None
        except a.RateLimitError:
            raise LLMError("the AI is busy; try again in a minute") from None
        except a.APIStatusError as exc:
            raise LLMError(f"AI error {exc.status_code}") from None
        except a.APIConnectionError:
            raise LLMError("couldn't reach the AI") from None
        self.last_cost = call_cost(getattr(resp, "model", None) or self.model, resp.usage)
        self.budget.record(self.last_cost)
        if resp.stop_reason == "refusal":
            raise LLMError("the AI declined that request")
        if resp.parsed_output is None:
            raise LLMError("the AI's reply couldn't be read")
        return resp.parsed_output


class FakeLLM:
    """Scripted replies for tests: each item is a dict (becomes output_format) or an exception."""

    def __init__(self, replies: list):
        self.replies = list(replies)
        self.calls: list[dict] = []
        self.last_cost = 0.0   # tests can script a cost with a "_cost" key

    def ask(self, system: str, messages: list[dict], output_format: type[T]) -> T:
        self.calls.append({"system": system, "messages": messages})
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        item = dict(item)
        self.last_cost = float(item.pop("_cost", 0.0))
        return output_format(**item)
