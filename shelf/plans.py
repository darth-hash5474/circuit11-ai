"""Managed-service plan config. Prices live in environment variables, never in code or templates.

  DESKFLYAI_MANAGED_ENABLED          1/0 master switch for managed checkout (default 1; 0 turns it off
                                     without touching the prices)
  DESKFLYAI_MANAGED_SETUP_FEE_USD    one-time setup fee (0 or empty = no setup fee)
  DESKFLYAI_MANAGED_MONTHLY_USD      monthly management plan (empty = quoted on a call; checkout disabled)
  DESKFLYAI_MANAGED_MONTHLY_CREDITS  customer messages included per month (default 2000)
  DESKFLYAI_BILLING_GRACE_DAYS       days after a failed payment before the plan is downgraded (default 7)
"""
import math
import os


def _money(name: str) -> float | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name) or default)
    except ValueError:
        return default
    return value if value > 0 else default


def _flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def managed_plan() -> dict:
    setup = _money("DESKFLYAI_MANAGED_SETUP_FEE_USD")
    monthly = _money("DESKFLYAI_MANAGED_MONTHLY_USD")
    return {
        "setup_fee_usd": setup or 0.0,
        "monthly_usd": monthly,
        "monthly_credits": _int("DESKFLYAI_MANAGED_MONTHLY_CREDITS", 2000),
        "available": _flag("DESKFLYAI_MANAGED_ENABLED", True) and bool(monthly and monthly >= 0.5),
        "grace_days": _int("DESKFLYAI_BILLING_GRACE_DAYS", 7),
    }
