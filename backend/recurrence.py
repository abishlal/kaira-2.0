"""Repeat rules for reminders.

Canonical forms (stored in the database):
  daily | weekdays | weekends | weekly:mon,thu | monthly:15
The time of day always comes from the reminder's scheduled time.
"""

import calendar
import datetime as dt

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_ALIASES = {"everyday": "daily", "every day": "daily", "day": "daily", "weekday": "weekdays",
            "weekend": "weekends", "week": "weekly", "month": "monthly"}


def normalize(rule: str | None, first: dt.datetime) -> str | None:
    """Turn user/Claude input into a canonical rule. `first` is the first occurrence. Raises ValueError."""
    if rule is None:
        return None
    r = " ".join(str(rule).lower().replace("every ", "").split()).strip()
    if r in ("", "none", "never", "once", "no"):
        return None
    r = _ALIASES.get(r, r)
    if r in ("daily", "weekdays", "weekends"):
        return r
    if r == "weekly":
        return f"weekly:{DAYS[first.weekday()]}"
    if r == "monthly":
        return f"monthly:{first.day}"
    if r.startswith("monthly:"):
        day = int(r.split(":", 1)[1])
        if not 1 <= day <= 31:
            raise ValueError("monthly day must be 1-31")
        return f"monthly:{day}"
    days_part = r.split(":", 1)[1] if r.startswith("weekly:") else r
    days = []
    for token in days_part.replace(" and ", ",").replace(" ", ",").split(","):
        token = token.strip()[:3]
        if not token:
            continue
        if token not in DAYS:
            raise ValueError(f"unknown repeat rule: {rule}")
        if token not in days:
            days.append(token)
    if not days:
        raise ValueError(f"unknown repeat rule: {rule}")
    return "weekly:" + ",".join(sorted(days, key=DAYS.index))


def _matches(rule: str, day: dt.date) -> bool:
    wd = day.weekday()
    if rule == "daily":
        return True
    if rule == "weekdays":
        return wd < 5
    if rule == "weekends":
        return wd >= 5
    if rule.startswith("weekly:"):
        return DAYS[wd] in rule.split(":", 1)[1].split(",")
    if rule.startswith("monthly:"):
        want = int(rule.split(":", 1)[1])
        return day.day == min(want, calendar.monthrange(day.year, day.month)[1])  # 31st -> last day
    raise ValueError(f"unknown repeat rule: {rule}")


def next_after(rule: str, scheduled: dt.datetime, now: dt.datetime) -> dt.datetime:
    """The first occurrence strictly after both `scheduled` and `now`, at `scheduled`'s time of day.
    Missed occurrences are skipped, never replayed."""
    floor = max(scheduled, now)
    day = floor.date()
    for _ in range(400):  # a monthly rule always matches within ~31 days; this is just a safety bound
        candidate = dt.datetime.combine(day, scheduled.time())
        if candidate > floor and _matches(rule, day):
            return candidate
        day += dt.timedelta(days=1)
    raise ValueError(f"no next occurrence for {rule}")


def _ordinal(n: int) -> str:
    suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def describe(rule: str | None) -> str | None:
    """Short label for the dashboard, e.g. 'Weekdays' or 'Mon, Thu'."""
    if not rule:
        return None
    if rule == "daily":
        return "Every day"
    if rule in ("weekdays", "weekends"):
        return rule.capitalize()
    if rule.startswith("weekly:"):
        days = rule.split(":", 1)[1].split(",")
        return "Every " + ", ".join(_DAY_NAMES[DAYS.index(d)] for d in days)
    if rule.startswith("monthly:"):
        return f"Monthly on the {_ordinal(int(rule.split(':', 1)[1]))}"
    return rule
