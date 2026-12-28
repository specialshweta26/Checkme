"""The calendar a model reads. Given only "2026-12-28" it has to work out the weekday itself, and "Thursday" came out a day late."""

from __future__ import annotations

from datetime import datetime, timedelta


def coming_days(now: datetime) -> str:
    """Today and the next seven days by name, from a local ``now``."""
    days = [now + timedelta(days=i) for i in range(8)]
    rest = ", ".join(f"{d:%a} {d:%Y-%m-%d}" for d in days[1:])
    return f"Today is {now:%A} {now:%Y-%m-%d}; coming days: {rest}. Take dates for named days from here."
