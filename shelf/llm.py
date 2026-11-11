"""Claude access for the Tech and the Demo Booth, with a fail-closed daily spend cap.

Anyone visiting the workshop can talk to the Tech and play with the Demo Booth, and every
message costs API money. So:
  * every call checks a daily budget BEFORE calling and records the real cost AFTER
    (SQLite, survives restarts, resets at midnight UTC)
  * no API key, or budget spent -> LLMError; the web layer shows a friendly fallback

Config (environment):
  AGENT_API_KEY                 the AI provider's key (required for real AI)
  AGENT_MODEL                   the model for every call (default gemini-3.1-flash-lite)
  AGENT_PROVIDER                "gemini" (default) or "anthropic"
  ANTHROPIC_API_KEY / GEMINI_API_KEY   still read when AGENT_API_KEY is not set
  DESKFLYAI_MODEL_LIVE         model for customer conversations
  DESKFLYAI_MODEL_TEST         model for owner test-drive and setup helper
  DESKFLYAI_MODEL              legacy fallback for both model settings
  DESKFLYAI_USER_DAILY_BUDGET_USD  per-account spending ceiling
  DESKFLYAI_DAILY_BUDGET_USD   default 3.00
  DESKFLYAI_DATA_DIR           where spend.db lives (default ./data)
"""
import json
import logging
import os
import math
import time
import urllib.error
import urllib.request
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol, TypeVar

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
T = TypeVar("T", bound=BaseModel)

ai_log = logging.getLogger("deskflyai.access")   # same stream as the request log, so `fly logs` shows why a reply failed


def _why(exc: Exception) -> str:
    """The provider's own explanation of a failure (status + its message). It describes the request, not the chat."""
    return f"{type(exc).__name__} status={getattr(exc, 'status_code', '-')} {str(getattr(exc, 'message', exc))[:300]}"


DEFAULT_GEMINI_MODEL = "gemini-3.1-flash-lite"   # gemini-2.5-* is closed to new API users (404)
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def provider() -> str:
    """Which AI service answers. AGENT_PROVIDER wins; otherwise a lone ANTHROPIC_API_KEY keeps working; otherwise Gemini."""
    chosen = os.environ.get("AGENT_PROVIDER", "").strip().lower()
    if chosen in ("gemini", "anthropic"):
        return chosen
    if not os.environ.get("AGENT_API_KEY", "").strip() and os.environ.get("ANTHROPIC_API_KEY", "").strip() \
            and not os.environ.get("GEMINI_API_KEY", "").strip():
        return "anthropic"
    return "gemini"


def agent_key() -> str:
    """The provider key, from AGENT_API_KEY first, then the provider's own variable name."""
    own = "ANTHROPIC_API_KEY" if provider() == "anthropic" else "GEMINI_API_KEY"
    return os.environ.get("AGENT_API_KEY", "").strip() or os.environ.get(own, "").strip()


FALLBACK_BETA = "server-side-fallback-2026-07-01"
# USD per million tokens. Unknown models use the highest known rate so cost is not understated.
PRICES = {
    "claude-fable-5-1": (10.0, 50.0), "claude-opus-5-5": (4.0, 20.0), "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
}
PRICES.update({"gemini-3.1-flash-lite": (0.25, 1.50), "gemini-3.5-flash": (1.50, 9.00), "gemini-2.5-flash": (0.30, 2.50), "gemini-2.5-flash-lite": (0.10, 0.40), "gemini-2.5-pro": (1.25, 10.0)})
UNKNOWN_PRICE = max(PRICES.values())
DEFAULT_REQUEST_RESERVE_USD = 1.00


def request_reserve_usd() -> float:
    try:
        amount = float(os.environ.get("DESKFLYAI_REQUEST_RESERVE_USD") or DEFAULT_REQUEST_RESERVE_USD)
    except ValueError:
        raise LLMError("the AI request budget reserve isn't configured correctly") from None
    if not math.isfinite(amount) or amount <= 0:
        raise LLMError("the AI request budget reserve must be positive")
    return amount


CHEAP_TASKS = frozenset({"greeting", "classification", "formatting"})
LIVE_TASKS = frozenset({"live_chat", "demo_site"})
EMBEDDING_TASK = "embedding"


def model_for_task(task: str) -> str:
    """Route by configured model tier; unrecognized task kinds fail toward premium."""
    task = (task or "").strip().lower()
    chosen = os.environ.get("AGENT_MODEL", "").strip()   # the one setting: beats every older model variable
    if chosen and task != EMBEDDING_TASK:
        return chosen
    legacy_default = os.environ.get("DESKFLYAI_MODEL", "").strip()
    premium = os.environ.get("MODEL_PREMIUM", "").strip()
    if task == EMBEDDING_TASK:
        embedding = os.environ.get("MODEL_EMBEDDING", "").strip()
        if not embedding:
            raise LLMError("The embedding model isn't configured.")
        return embedding
    if task in CHEAP_TASKS:
        return (os.environ.get("MODEL_CHEAP", "").strip() or premium or legacy_default
                or (DEFAULT_GEMINI_MODEL if provider() == "gemini" else ""))
    if premium:
        return premium
    legacy_setting = "DESKFLYAI_MODEL_LIVE" if task in LIVE_TASKS else "DESKFLYAI_MODEL_TEST"
    configured = os.environ.get(legacy_setting, "").strip() or legacy_default
    return configured or (DEFAULT_GEMINI_MODEL if provider() == "gemini" else "")


class LLMError(RuntimeError):
    """A model call failed or was refused; message is safe to show (never contains the key)."""


class BudgetExceeded(LLMError):
    pass


class LLMTimeout(LLMError):
    pass


def _positive_setting(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except ValueError:
        raise LLMError(f"{name} must be a positive number.") from None
    if not math.isfinite(value) or value <= 0:
        raise LLMError(f"{name} must be a positive number.")
    return value


def _positive_integer_setting(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        raise LLMError(f"{name} must be a positive integer.") from None
    if value <= 0:
        raise LLMError(f"{name} must be a positive integer.")
    return value


def call_cost(model: str, usage) -> float:
    """Price regular and cached tokens using the configured model's published rate."""
    input_price, output_price = PRICES.get(model, UNKNOWN_PRICE)
    g = lambda name: getattr(usage, name, 0) or 0  # noqa: E731
    return (g("input_tokens") * input_price
            + g("cache_creation_input_tokens") * input_price * 1.25
            + g("cache_read_input_tokens") * input_price * 0.1
            + g("output_tokens") * output_price) / 1_000_000


class SpendLedger:
    def __init__(self, path: Path, daily_limit_usd: float, today=None):
        if not math.isfinite(daily_limit_usd) or daily_limit_usd < 0:
            raise ValueError("The daily AI budget must be finite and non-negative.")
        self.path, self.limit = Path(path), daily_limit_usd
        self.today = today or (lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS spend (day TEXT PRIMARY KEY, usd REAL NOT NULL, calls INTEGER NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS spend_reservations "
                      "(request_id TEXT PRIMARY KEY, day TEXT NOT NULL, usd REAL NOT NULL)")

    @classmethod
    def from_env(cls) -> "SpendLedger":
        data = Path(os.environ.get("DESKFLYAI_DATA_DIR") or ROOT / "data")
        return cls(data / "spend.db", float(os.environ.get("DESKFLYAI_DAILY_BUDGET_USD") or 3.0))

    def _conn(self):
        return sqlite3.connect(self.path, timeout=10, isolation_level=None)

    def spent_today(self) -> float:
        with self._conn() as c:
            row = c.execute("SELECT usd FROM spend WHERE day = ?", (self.today(),)).fetchone()
        return row[0] if row else 0.0

    def check(self, reserve_usd: float = 0.0) -> None:
        day = self.today()
        with self._conn() as c:
            spent = c.execute("SELECT usd FROM spend WHERE day = ?", (day,)).fetchone()
            reserved = c.execute("SELECT COALESCE(SUM(usd), 0) FROM spend_reservations WHERE day = ?",
                                 (day,)).fetchone()[0]
        used = (spent[0] if spent else 0.0) + reserved
        if (not math.isfinite(reserve_usd) or reserve_usd < 0
                or used >= self.limit or used + reserve_usd > self.limit):
            raise BudgetExceeded("today's AI budget is used up")

    def record(self, usd: float) -> None:
        if not math.isfinite(usd) or usd < 0:
            raise ValueError("AI usage cost must be finite and non-negative.")
        with self._lock, self._conn() as c:
            c.execute("INSERT INTO spend (day, usd, calls) VALUES (?, ?, 1) "
                      "ON CONFLICT(day) DO UPDATE SET usd = usd + excluded.usd, calls = calls + 1", (self.today(), usd))

    def reserve(self, request_id: str, usd: float = DEFAULT_REQUEST_RESERVE_USD) -> None:
        if not request_id or not math.isfinite(usd) or usd <= 0:
            raise ValueError("A request ID and positive AI budget reservation are required.")
        day = self.today()
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            spent = c.execute("SELECT usd FROM spend WHERE day = ?", (day,)).fetchone()
            reserved = c.execute("SELECT COALESCE(SUM(usd), 0) FROM spend_reservations WHERE day = ?",
                                 (day,)).fetchone()[0]
            if (spent[0] if spent else 0.0) + reserved + usd > self.limit:
                c.execute("ROLLBACK")
                raise BudgetExceeded("today's AI budget is used up")
            try:
                c.execute("INSERT INTO spend_reservations (request_id, day, usd) VALUES (?, ?, ?)",
                          (request_id, day, usd))
            except sqlite3.IntegrityError:
                c.execute("ROLLBACK")
                raise BudgetExceeded("this AI request has already been processed") from None
            c.execute("COMMIT")

    def settle(self, request_id: str, usd: float) -> None:
        if not math.isfinite(usd) or usd < 0:
            raise ValueError("AI usage cost must be finite and non-negative.")
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            reservation = c.execute(
                "SELECT day FROM spend_reservations WHERE request_id = ?", (request_id,)
            ).fetchone()
            if not reservation:
                c.execute("ROLLBACK")
                raise RuntimeError("The AI budget reservation is missing.")
            c.execute(
                "INSERT INTO spend (day, usd, calls) VALUES (?, ?, 1) "
                "ON CONFLICT(day) DO UPDATE SET usd = usd + excluded.usd, calls = calls + 1",
                (reservation[0], usd),
            )
            c.execute("DELETE FROM spend_reservations WHERE request_id = ?", (request_id,))
            c.execute("COMMIT")

    def release(self, request_id: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM spend_reservations WHERE request_id = ?", (request_id,))


class LLM(Protocol):
    def ask(self, system: str, messages: list[dict], output_format: type[T],
            task: str = "test_drive") -> T: ...


class ClaudeLLM:
    def __init__(self, budget: SpendLedger, model: str | None = None, effort: str = "low", client=None):
        import anthropic  # reads ANTHROPIC_API_KEY from the environment; never logged

        self._a = anthropic
        self.model_override = model
        self.effort = effort  # low keeps chat snappy and cheap
        self.budget = budget
        timeout = _positive_setting("DESKFLYAI_EXECUTION_TIMEOUT_SECONDS", 60.0)
        self.client = client or anthropic.Anthropic(timeout=timeout, max_retries=0)
        self.last_model: str | None = None
        self.last_input_tokens = 0
        self.last_output_tokens = 0
        self.last_cache_read_tokens = 0
        self.last_cache_creation_tokens = 0
        self.last_cost = 0.0

    def ask(self, system: str, messages: list[dict], output_format: type[T],
            task: str = "test_drive") -> T:
        a = self._a
        self.last_model = None
        self.last_input_tokens = 0
        self.last_output_tokens = 0
        self.last_cache_read_tokens = 0
        self.last_cache_creation_tokens = 0
        self.last_cost = 0.0
        model = self.model_override or model_for_task(task)
        if not model:
            raise LLMError("the AI model isn't configured")
        token_budget = _positive_integer_setting("DESKFLYAI_TOKEN_BUDGET", 20_000)
        estimated_input = (len(system) + sum(len(str(item.get("content", ""))) for item in messages) + 3) // 4
        max_tokens = min(4000, token_budget - estimated_input)
        if max_tokens <= 0:
            raise BudgetExceeded("this request exceeds the configured token budget")
        reservation_id = secrets.token_urlsafe(24)
        self.budget.reserve(reservation_id, request_reserve_usd())
        settled = False
        try:
            self.last_model = model
            resp = self.client.beta.messages.parse(
                model=model, max_tokens=max_tokens, system=system, messages=messages,
                cache_control={"type": "ephemeral"},
                output_format=output_format, output_config={"effort": self.effort},
                betas=[FALLBACK_BETA], fallbacks="default",
            )
            self.last_model = getattr(resp, "model", None) or model
            self.last_input_tokens = getattr(resp.usage, "input_tokens", 0) or 0
            self.last_output_tokens = getattr(resp.usage, "output_tokens", 0) or 0
            self.last_cache_read_tokens = getattr(resp.usage, "cache_read_input_tokens", 0) or 0
            self.last_cache_creation_tokens = getattr(resp.usage, "cache_creation_input_tokens", 0) or 0
            self.last_cost = call_cost(self.last_model, resp.usage)
            self.budget.settle(reservation_id, self.last_cost)
            settled = True
        except a.AuthenticationError as exc:
            ai_log.error("AI CALL FAILED model=%s %s", model, _why(exc))
            raise LLMError("the AI key is missing or invalid") from None
        except a.RateLimitError as exc:
            ai_log.error("AI CALL FAILED model=%s %s", model, _why(exc))
            raise LLMError("the AI is busy; try again in a minute") from None
        except a.APIStatusError as exc:
            ai_log.error("AI CALL FAILED model=%s %s", model, _why(exc))
            raise LLMError(f"AI error {exc.status_code}") from None
        except a.APITimeoutError as exc:
            ai_log.error("AI CALL FAILED model=%s %s", model, _why(exc))
            raise LLMTimeout("the AI request exceeded its time limit") from None
        except a.APIConnectionError as exc:
            ai_log.error("AI CALL FAILED model=%s %s", model, _why(exc))
            raise LLMError("couldn't reach the AI") from None
        finally:
            if not settled:
                self.budget.release(reservation_id)
        if resp.stop_reason == "refusal":
            raise LLMError("the AI declined that request")
        if resp.parsed_output is None:
            raise LLMError("the AI's reply couldn't be read")
        return resp.parsed_output


class GeminiLLM:
    """Gemini over its REST API (no extra package). Same budget rules as ClaudeLLM: reserve first, settle after."""

    def __init__(self, budget: SpendLedger, model: str | None = None, key: str | None = None,
                 opener=urllib.request.urlopen, sleep=time.sleep):
        self.model_override = model
        self.budget = budget
        self._key = key
        self._open, self._sleep = opener, sleep
        self.timeout = _positive_setting("DESKFLYAI_EXECUTION_TIMEOUT_SECONDS", 60.0)
        self.last_model: str | None = None
        self.last_input_tokens = 0
        self.last_output_tokens = 0
        self.last_cache_read_tokens = 0
        self.last_cache_creation_tokens = 0
        self.last_cost = 0.0

    def _post(self, model: str, body: bytes) -> dict:
        req = urllib.request.Request(GEMINI_URL.format(model=model), data=body, method="POST",
                                     headers={"content-type": "application/json",
                                              "x-goog-api-key": self._key or agent_key()})
        for attempt in range(2):
            try:
                with self._open(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read())
            except urllib.error.HTTPError as exc:
                try:
                    detail = exc.read()[:300].decode("utf-8", "replace")   # Google's own explanation; describes the request
                except Exception:   # noqa: BLE001
                    detail = ""
                ai_log.error("AI CALL FAILED model=%s Gemini status=%s %s", model, exc.code, detail)
                if exc.code in (400, 401, 403):
                    raise LLMError("the AI key is missing or invalid") from None
                if exc.code in (429, 500, 503) and attempt == 0:
                    self._sleep(2)
                    continue
                if exc.code == 429:
                    raise LLMError("the AI is busy; try again in a minute") from None
                if exc.code == 404:
                    raise LLMError(f"AI error 404: Google has no model named {model!r}. Check the model secrets") from None
                raise LLMError(f"AI error {exc.code}") from None
            except TimeoutError:
                ai_log.error("AI CALL FAILED model=%s Gemini timeout", model)
                raise LLMTimeout("the AI request exceeded its time limit") from None
            except urllib.error.URLError as exc:
                ai_log.error("AI CALL FAILED model=%s Gemini %s", model, type(exc.reason).__name__)
                raise LLMError("couldn't reach the AI") from None
        raise LLMError("couldn't reach the AI")

    def ask(self, system: str, messages: list[dict], output_format: type[T],
            task: str = "test_drive") -> T:
        self.last_model = None
        self.last_input_tokens = self.last_output_tokens = 0
        self.last_cache_read_tokens = self.last_cache_creation_tokens = 0
        self.last_cost = 0.0
        if not (self._key or agent_key()):
            raise LLMError("the AI key is missing or invalid")
        model = self.model_override or model_for_task(task)
        if not model:
            raise LLMError("the AI model isn't configured")
        token_budget = _positive_integer_setting("DESKFLYAI_TOKEN_BUDGET", 20_000)
        estimated_input = (len(system) + sum(len(str(item.get("content", ""))) for item in messages) + 3) // 4
        max_tokens = min(4000, token_budget - estimated_input)
        if max_tokens <= 0:
            raise BudgetExceeded("this request exceeds the configured token budget")
        contents = [{"role": "model" if m.get("role") == "assistant" else "user",
                     "parts": [{"text": str(m.get("content", ""))}]} for m in messages] or \
                   [{"role": "user", "parts": [{"text": "Hello"}]}]
        body = json.dumps({
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": {"responseMimeType": "application/json",
                                 "responseJsonSchema": output_format.model_json_schema(),
                                 "maxOutputTokens": max_tokens, "temperature": 0.4},
        }).encode()
        reservation_id = secrets.token_urlsafe(24)
        self.budget.reserve(reservation_id, request_reserve_usd())
        settled = False
        try:
            self.last_model = model
            data = self._post(model, body)
            usage = data.get("usageMetadata") or {}
            cached = usage.get("cachedContentTokenCount", 0) or 0
            self.last_input_tokens = max((usage.get("promptTokenCount", 0) or 0) - cached, 0)
            self.last_cache_read_tokens = cached
            # thinking tokens are billed as output
            self.last_output_tokens = (usage.get("candidatesTokenCount", 0) or 0) + (usage.get("thoughtsTokenCount", 0) or 0)
            self.last_cost = call_cost(model, type("U", (), {
                "input_tokens": self.last_input_tokens, "output_tokens": self.last_output_tokens,
                "cache_read_input_tokens": cached, "cache_creation_input_tokens": 0})())
            self.budget.settle(reservation_id, self.last_cost)
            settled = True
        finally:
            if not settled:
                self.budget.release(reservation_id)
        candidates = data.get("candidates") or []
        if not candidates:
            raise LLMError("the AI declined that request")
        try:
            text = candidates[0]["content"]["parts"][0]["text"]
            return output_format.model_validate_json(text)
        except (KeyError, IndexError, TypeError, ValueError):
            raise LLMError("the AI's reply couldn't be read") from None


class FakeLLM:
    """Scripted replies for tests: each item is a dict (becomes output_format) or an exception."""

    def __init__(self, replies: list):
        self.replies = list(replies)
        self.calls: list[dict] = []
        self.last_cost = 0.0   # tests can script a cost with a "_cost" key
        self.last_model = "fake-model"
        self.last_input_tokens = 0
        self.last_output_tokens = 0
        self.last_cache_read_tokens = 0
        self.last_cache_creation_tokens = 0

    def ask(self, system: str, messages: list[dict], output_format: type[T],
            task: str = "test_drive") -> T:
        self.calls.append({"system": system, "messages": messages, "task": task})
        self.last_model = None
        self.last_input_tokens = 0
        self.last_output_tokens = 0
        self.last_cache_read_tokens = 0
        self.last_cache_creation_tokens = 0
        self.last_cost = 0.0
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        item = dict(item)
        self.last_cost = float(item.pop("_cost", 0.0))
        self.last_input_tokens = int(item.pop("_input_tokens", 0))
        self.last_output_tokens = int(item.pop("_output_tokens", 0))
        self.last_cache_read_tokens = int(item.pop("_cache_read_tokens", 0))
        self.last_cache_creation_tokens = int(item.pop("_cache_creation_tokens", 0))
        self.last_model = "fake-model"
        return output_format(**item)
