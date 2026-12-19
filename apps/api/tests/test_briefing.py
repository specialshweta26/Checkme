"""The morning briefing without a database: when it is due, the text, and the quiet day."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.goals import briefing
from app.models import User


def _at(hh, mm):
    # 2026-12-19 in Asia/Kolkata (UTC+5:30)
    return datetime(2026, 12, 19, hh, mm, tzinfo=timezone.utc)


def test_due_at_local_morning_once_a_day():
    s = {"on": True, "time": "07:30", "briefed_on": ""}
    assert not briefing.is_due(s, "Asia/Kolkata", _at(1, 59))  # 07:29 local
    assert briefing.is_due(s, "Asia/Kolkata", _at(2, 0))  # 07:30 local
    assert not briefing.is_due(s, "Asia/Kolkata", _at(6, 30))  # 12:00 local: missed, wait for tomorrow
    assert not briefing.is_due({**s, "briefed_on": "2026-12-19"}, "Asia/Kolkata", _at(2, 30))
    assert not briefing.is_due({**s, "on": False}, "Asia/Kolkata", _at(2, 30))
    assert briefing.is_due(s, "America/New_York", datetime(2026, 12, 19, 12, 31, tzinfo=timezone.utc))  # 07:31 EST


def test_settings_defaults_and_time():
    assert briefing.settings_of(None) == {"on": True, "time": "07:30", "channel": False, "briefed_on": ""}
    assert briefing.clean_time("7:05") == "07:05"
    with pytest.raises(ValueError):
        briefing.clean_time("25:00")


def test_quiet_day_is_one_line_and_buckets_render():
    user = User(email="asha@x.test", display_name="Asha Rao", timezone="Asia/Kolkata", primary_provider="google")
    empty = {b: [] for b in briefing.BUCKETS}
    text = briefing.as_text(user, _at(2, 0), empty)
    assert text.count("\n") == 0 and briefing.QUIET in text and "Asha" in text
    full = {**empty, "actions": [{"text": "Plan waiting for your OK: Draft reply", "href": "/approvals"}]}
    text = briefing.as_text(user, _at(2, 0), full)
    assert "*Action items*" in text and "• Plan waiting for your OK: Draft reply" in text and "Highlights" not in text


def test_cap_adds_more_line():
    lines = [{"text": str(i), "href": ""} for i in range(8)]
    out = briefing._cap(lines, "items")
    assert len(out) == briefing.PER_BUCKET + 1 and out[-1]["text"] == "…and 3 more items"
