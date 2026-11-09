"""Managed-service plan config. Prices live in environment variables, never in code or templates.

  CORTEXMODS_MANAGED_SETUP_FEE_USD    one-time setup fee (0 or empty = no setup fee)
  CORTEXMODS_MANAGED_MONTHLY_USD      monthly management plan (empty = quoted on a call; checkout disabled)
  CORTEXMODS_MANAGED_MONTHLY_CREDITS  customer messages included per month (default 2000)
  CORTEXMODS_BILLING_GRACE_DAYS       days after a failed payment before the plan is downgraded (default 7)
  CORTEXMODS_BOOKING_URL              where "Book a setup call" goes (https only; else a mailto link)
"""
import math
import os
from urllib.parse import urlsplit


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


def managed_plan() -> dict:
    setup = _money("CORTEXMODS_MANAGED_SETUP_FEE_USD")
    monthly = _money("CORTEXMODS_MANAGED_MONTHLY_USD")
    return {
        "setup_fee_usd": setup or 0.0,
        "monthly_usd": monthly,
        "monthly_credits": _int("CORTEXMODS_MANAGED_MONTHLY_CREDITS", 2000),
        "available": bool(monthly and monthly >= 0.5),
        "grace_days": _int("CORTEXMODS_BILLING_GRACE_DAYS", 7),
    }


def booking_url(contact_email: str) -> str:
    url = os.environ.get("CORTEXMODS_BOOKING_URL", "").strip()
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.netloc:
        return url
    return f"mailto:{contact_email}?subject=Managed%20AI%20assistant%20setup%20call"
