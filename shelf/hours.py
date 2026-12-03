"""Business hours: stored per workspace as JSON, described honestly to end customers.

Shape:
    {"timezone": "America/Chicago",
     "days": {"mon": ["08:00", "17:00"], "tue": ["08:00", "17:00"], ...},   # missing day = closed
     "fallback_text": "optional extra sentence, e.g. 'For emergencies call 316-555-0100.'"}

We never invent a response time. Without hours we say a person will reply but don't say when.
"""
import json
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_NAMES = {"mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu", "fri": "Fri", "sat": "Sat", "sun": "Sun"}
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
TZ_SHORT = {"America/Chicago": "CT", "America/New_York": "ET", "America/Denver": "MT",
            "America/Los_Angeles": "PT", "America/Phoenix": "MST", "UTC": "UTC"}


class HoursError(ValueError):
    pass


def clean_hours(raw: dict | None) -> dict:
    """Validate business hours from the console. Raises HoursError with a readable message."""
    raw = raw or {}
    tz = str(raw.get("timezone") or "").strip()
    days = raw.get("days") or {}
    fallback = str(raw.get("fallback_text") or "").strip()[:300]
    if not tz and not days:
        return {"fallback_text": fallback} if fallback else {}
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise HoursError("Choose a valid time zone, like America/Chicago.") from None
    out_days = {}
    if not isinstance(days, dict):
        raise HoursError("Business hours must list days.")
    for day, span in days.items():
        if day not in DAYS:
            raise HoursError(f"Unknown day '{day}'.")
        if not span:
            continue
        if not (isinstance(span, (list, tuple)) and len(span) == 2
                and all(isinstance(t, str) and TIME_RE.match(t) for t in span)):
            raise HoursError("Use times like 08:00 and 17:00.")
        if span[0] >= span[1]:
            raise HoursError(f"On {DAY_NAMES[day]}, the closing time must be after the opening time.")
        out_days[day] = [span[0], span[1]]
    result = {"timezone": tz, "days": out_days}
    if fallback:
        result["fallback_text"] = fallback
    return result


def parse(value) -> dict:
    if isinstance(value, dict):
        return value
    try:
        data = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def is_set(hours: dict) -> bool:
    return bool(hours.get("timezone") and hours.get("days"))


def _fmt(t: str) -> str:
    h, m = (int(x) for x in t.split(":"))
    suffix = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d} {suffix}" if m else f"{h12} {suffix}"


def describe(hours: dict) -> str:
    """'Mon-Fri 8 AM-5 PM, Sat 9 AM-12 PM CT'. Empty string when hours aren't set."""
    if not is_set(hours):
        return ""
    groups: list[tuple[list[str], tuple[str, str]]] = []
    for day in DAYS:
        span = hours["days"].get(day)
        if not span:
            continue
        span = tuple(span)
        if groups and groups[-1][1] == span and DAYS.index(groups[-1][0][-1]) == DAYS.index(day) - 1:
            groups[-1][0].append(day)
        else:
            groups.append(([day], span))
    parts = []
    for days, (start, end) in groups:
        label = DAY_NAMES[days[0]] if len(days) == 1 else f"{DAY_NAMES[days[0]]}-{DAY_NAMES[days[-1]]}"
        parts.append(f"{label} {_fmt(start)}-{_fmt(end)}")
    tz = hours["timezone"]
    return ", ".join(parts) + f" {TZ_SHORT.get(tz, tz)}"


def is_open(hours: dict, now: datetime | None = None) -> bool | None:
    """True/False when hours are set, None when unknown."""
    if not is_set(hours):
        return None
    local = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(hours["timezone"]))
    span = hours["days"].get(DAYS[local.weekday()])
    if not span:
        return False
    return span[0] <= local.strftime("%H:%M") < span[1]


def next_steps_text(hours: dict, contact_captured: bool) -> str:
    """What we honestly tell an end customer after a handoff."""
    desc = describe(hours)
    if desc:
        text = f"I've passed this to the team. They reply during business hours ({desc})."
    else:
        text = "I've passed this to the team. A person will reply, but I can't promise a specific time."
    if not contact_captured:
        text += " If you might leave this page, share an email or phone number so they can reach you."
    extra = hours.get("fallback_text")
    if extra:
        text += " " + extra
    return text
