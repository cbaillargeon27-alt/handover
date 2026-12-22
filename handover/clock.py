"""A single place that answers 'what time is it', so the seeded world and the
checker agree, and so tests can freeze time."""

from datetime import datetime, timedelta, timezone

_FROZEN = None


def freeze(dt):
    global _FROZEN
    _FROZEN = dt


def now():
    return _FROZEN or datetime.now(timezone.utc)


def now_iso():
    return now().isoformat(timespec="seconds")


def iso(dt):
    return dt.isoformat(timespec="seconds")


def parse(s):
    if not s:
        return None
    return datetime.fromisoformat(s)


def days_ago(n):
    return now() - timedelta(days=n)


def business_days_between(a, b):
    """Whole business days between two datetimes (weekends excluded)."""
    if a > b:
        a, b = b, a
    days = 0
    cur = a
    while (b - cur).total_seconds() >= 86400:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            days += 1
    return days
