"""Workspace metering, run limits, and content-free provider usage logging."""
import math
import os
import time
from collections.abc import Callable
from typing import TypeVar

from .llm import LLM, LLMTimeout

T = TypeVar("T")


class DuplicateUsageRequest(Exception):
    pass


class WorkspaceBudgetExceeded(Exception):
    pass


class CreditsExhausted(Exception):
    pass


class ExecutionLimitReached(Exception):
    def __init__(self, status: str):
        self.status = status
        super().__init__(status)


def _positive_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        raise ValueError(f"{name} must be a positive integer.") from None
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer.")
    return value


def _positive_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except ValueError:
        raise ValueError(f"{name} must be a positive number.") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive number.")
    return value


class ExecutionGuard:
    def __init__(self, max_steps: int = 8, token_budget: int = 20_000,
                 timeout_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic):
        if max_steps < 1 or token_budget < 1 or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("Execution limits must be positive.")
        self.max_steps = max_steps
        self.token_budget = token_budget
        self.timeout_seconds = timeout_seconds
        self.clock = clock
        self.started_at = clock()
        self.steps = 0
        self.tokens_used = 0

    @classmethod
    def from_env(cls) -> "ExecutionGuard":
        return cls(
            max_steps=_positive_int("MAX_STEPS", 8),
            token_budget=_positive_int("CORTEXMODS_TOKEN_BUDGET", 20_000),
            timeout_seconds=_positive_float("CORTEXMODS_EXECUTION_TIMEOUT_SECONDS", 60.0),
        )

    def before_step(self) -> None:
        if self.clock() - self.started_at >= self.timeout_seconds:
            raise ExecutionLimitReached("timeout_reached")
        if self.steps >= self.max_steps:
            raise ExecutionLimitReached("step_limit_reached")
        self.steps += 1

    def record_tokens(self, count: int) -> None:
        if count < 0:
            raise ValueError("Token usage must not be negative.")
        self.tokens_used += count
        if self.tokens_used > self.token_budget:
            raise ExecutionLimitReached("budget_reached")
        if self.clock() - self.started_at >= self.timeout_seconds:
            raise ExecutionLimitReached("timeout_reached")


class GuardedLLM:
    """Apply invocation-wide step, token, and time limits to every model call."""

    def __init__(self, llm: LLM, guard: ExecutionGuard):
        self._llm = llm
        self._guard = guard

    def ask(self, system, messages, output_format, task="test_drive"):
        self._guard.before_step()
        result = self._llm.ask(system, messages, output_format, task=task)
        used = (getattr(self._llm, "last_input_tokens", 0)
                + getattr(self._llm, "last_output_tokens", 0))
        self._guard.record_tokens(used)
        return result


def execute_logged(
    store,
    user_id: int | None,
    assistant_id: str | None,
    request_id: str,
    kind: str,
    daily_limit_usd: float,
    llm_factory: Callable[[], LLM],
    operation: Callable[[LLM], T],
    reserve_usd: float = 1.00,
    on_usage: Callable[[float], None] | None = None,
    workspace_id: int | None = None,
    meter_credits: bool = True,
) -> T:
    """Run one guarded operation, reserve managed credits, and log provider metadata only."""
    llm = None
    credit_reserved = False
    usage_reserved = False
    guard = ExecutionGuard.from_env()
    try:
        if meter_credits and workspace_id is not None and user_id is not None:
            credit_state = store.reserve_workspace_credit(
                user_id, workspace_id, request_id, assistant_id, "chat" if kind == "live_chat" else "tool"
            )
            if credit_state == "limited":
                raise CreditsExhausted
            if credit_state == "duplicate":
                raise DuplicateUsageRequest
            # "exempt": an unlocked operator session. Nothing was taken, so there is nothing to settle or
            # refund; the store already wrote the exempt ledger row and audit entry.
            credit_reserved = credit_state == "reserved"

        if user_id is not None:
            reservation = store.reserve_api_usage(
                user_id, request_id, reserve_usd, daily_limit_usd, workspace_id=workspace_id
            )
            if reservation == "limited":
                raise WorkspaceBudgetExceeded
            if reservation != "reserved":
                raise DuplicateUsageRequest
            usage_reserved = True

        llm = llm_factory()
        result = operation(GuardedLLM(llm, guard))
    except Exception as exc:
        if llm is not None and getattr(llm, "last_model", None) is not None:
            _record(store, user_id, workspace_id, assistant_id, request_id, kind, llm,
                    success=False, on_usage=on_usage)
        elif user_id is not None and usage_reserved:
            store.release_api_usage(user_id, request_id)
        if credit_reserved:
            store.finish_workspace_execution(user_id, request_id, success=False)
        if isinstance(exc, LLMTimeout):
            raise ExecutionLimitReached("timeout_reached") from exc
        raise

    if getattr(llm, "last_model", None) is not None:
        _record(store, user_id, workspace_id, assistant_id, request_id, kind, llm,
                success=True, on_usage=on_usage)
    elif user_id is not None and usage_reserved:
        store.release_api_usage(user_id, request_id)
    if credit_reserved:
        store.finish_workspace_execution(user_id, request_id, success=True)
    return result


def _record(store, user_id, workspace_id, assistant_id, request_id, kind, llm,
            success: bool, on_usage: Callable[[float], None] | None) -> None:
    cost = float(getattr(llm, "last_cost", 0.0))
    if not math.isfinite(cost) or cost < 0:
        raise ValueError("The provider returned invalid usage cost metadata.")
    store.record_api_usage(
        user_id, assistant_id, request_id, llm.last_model,
        getattr(llm, "last_input_tokens", 0), getattr(llm, "last_output_tokens", 0),
        getattr(llm, "last_cache_read_tokens", 0),
        getattr(llm, "last_cache_creation_tokens", 0), cost, kind, success=success,
        workspace_id=workspace_id,
    )
    if on_usage is not None:
        on_usage(cost)
