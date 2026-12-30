"""Nudges without a database (docs/NUDGES.md): quiet hours, settings, the meeting collector, texts and times."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.nudges import collect, service

IST_2230 = datetime(2026, 12, 21, 17, 0, tzinfo=timezone.utc)  # 22:30 in Asia/Kolkata
IST_1200 = datetime(2026, 12, 21, 6, 30, tzinfo=timezone.utc)  # 12:00 in Asia/Kolkata
USER = SimpleNamespace(id="u1", timezone="Asia/Kolkata")


def test_settings_defaults_and_clamps():
    s = service.settings_of(None)
    assert s["on"] and s["quiet"] and s["desktop"] and s["channel"]
    assert s["quiet_start"] == "22:00" and s["quiet_end"] == "08:00"
    assert all(s["kinds"][k] for k in service.KINDS)
    s = service.settings_of(SimpleNamespace(settings={"kinds": {"goal": False}, "meeting_lead": 999, "brief_lead": "x", "junk": 1}))
    assert s["kinds"]["goal"] is False and s["kinds"]["meeting"] is True
    assert s["meeting_lead"] == 120 and s["brief_lead"] == 60 and "junk" not in s
    assert not service.kind_on({**s, "on": False}, "meeting")


def test_quiet_hours_wrap_midnight_and_end():
    s = service.settings_of(None)
    assert service.in_quiet(s, "Asia/Kolkata", IST_2230)
    assert not service.in_quiet(s, "Asia/Kolkata", IST_1200)
    ends = service.quiet_ends(s, "Asia/Kolkata", IST_2230)
    assert ends == datetime(2026, 12, 22, 2, 30, tzinfo=timezone.utc)  # 08:00 IST next day
    assert service.quiet_ends(s, "Asia/Kolkata", IST_1200) == IST_1200
    early = datetime(2026, 12, 21, 0, 30, tzinfo=timezone.utc)  # 06:00 IST: ends the same morning
    assert service.quiet_ends(s, "Asia/Kolkata", early) == datetime(2026, 12, 21, 2, 30, tzinfo=timezone.utc)


def test_quiet_hours_daytime_window_and_off():
    s = {**service.settings_of(None), "quiet_start": "13:00", "quiet_end": "14:00"}
    assert not service.in_quiet(s, "Asia/Kolkata", IST_1200)
    assert service.in_quiet(s, "Asia/Kolkata", IST_1200 + timedelta(hours=1, minutes=10))
    assert not service.in_quiet({**s, "quiet": False}, "Asia/Kolkata", IST_1200 + timedelta(hours=1, minutes=10))


def test_clean_time():
    assert service.clean_time("7:05") == "07:05"
    with pytest.raises(ValueError):
        service.clean_time("25:00")


def _event(start: datetime, **kw):
    return {"event_id": "ev1", "title": "Design review", "start_iso": start.isoformat(), "attendees": ["Asha", "Ben"],
            "attendee_count": 2, "join_url": "https://meet.google.com/abc-defg-hij", **kw}  # fmt: skip


def test_meeting_and_brief_nudges():
    s = service.settings_of(None)
    start = IST_1200 + timedelta(minutes=50)
    got = {c["kind"]: c for c in collect.meetings([_event(start)], USER, s, IST_1200)}
    assert set(got) == {"meeting", "brief"}
    m, b = got["meeting"], got["brief"]
    assert m["notify_at"] == start - timedelta(minutes=10) and m["expires_at"] == start + timedelta(minutes=5)
    assert m["href"].startswith("https://meet.google.com/") and m["action"] == "Join"
    assert "Design review starts today 12:50 PM" == m["title"] and "with Asha, Ben" in m["body"]
    assert b["notify_at"] == IST_1200 and b["title"] == "Prepare the brief for Design review" and b["action"] == "Prepare brief"
    # Same meeting, same keys; a moved meeting gets new keys.
    again = collect.meetings([_event(start)], USER, s, IST_1200 + timedelta(minutes=5))
    assert {c["key"] for c in again} == {m["key"], b["key"]}
    moved = collect.meetings([_event(start + timedelta(minutes=30))], USER, s, IST_1200)
    assert not ({c["key"] for c in moved} & {m["key"], b["key"]})


def test_meeting_rules():
    s = service.settings_of(None)
    solo = _event(IST_1200 + timedelta(minutes=30), attendees=[], attendee_count=0, join_url=None)
    got = collect.meetings([solo], USER, s, IST_1200)
    assert [c["kind"] for c in got] == ["meeting"] and got[0]["href"] == "/meetings"  # no brief for a solo block
    assert collect.meetings([_event(IST_1200 - timedelta(minutes=1))], USER, s, IST_1200) == []  # already started
    assert collect.meetings([_event(IST_1200 + timedelta(hours=1), all_day=True)], USER, s, IST_1200) == []
    far = collect.meetings([_event(IST_1200 + timedelta(hours=5))], USER, s, IST_1200)
    assert far == []  # outside both horizons: made on a later scan


def test_when_text():
    assert collect.when_text(IST_1200 + timedelta(hours=5), "Asia/Kolkata", IST_1200) == "today 5:00 PM"
    assert collect.when_text(IST_1200 + timedelta(days=1), "Asia/Kolkata", IST_1200) == "tomorrow 12:00 PM"
    assert collect.when_text(IST_1200 + timedelta(days=3), "Asia/Kolkata", IST_1200) == "Thu 24 Dec, 12:00 PM"


def test_push_text_has_a_full_link(monkeypatch):
    from app.models import Nudge
    from app.nudges import engine

    monkeypatch.setattr("app.config.get_settings", lambda: SimpleNamespace(public_web_url="https://lumio.test/"))
    n = Nudge(title="Due today 5:00 PM: Send the deck", body="You promised Asha.", href="/inbox?mail=1", action="Open the email")
    text = engine.push_text(n)
    assert text.splitlines() == ["Lumio reminder: Due today 5:00 PM: Send the deck", "You promised Asha.",
                                 "Open the email: https://lumio.test/inbox?mail=1"]  # fmt: skip


def test_reminder_time():
    from app.nudges.routes import reminder_time

    user = SimpleNamespace(timezone="Asia/Kolkata")
    assert reminder_time(user, None, 30, IST_1200) == IST_1200 + timedelta(minutes=30)
    assert reminder_time(user, "2026-12-21T18:00", None, IST_1200) == datetime(2026, 12, 21, 12, 30, tzinfo=timezone.utc)
    for bad in ((None, None), ("2026-12-20T10:00", None), ("soon", None), (None, 0)):
        with pytest.raises(ValueError):
            reminder_time(user, *bad, IST_1200)


def test_a_notification_opens_what_it_was_about():
    from app.models import Nudge
    from app.nudges.service import open_href

    def href(value):
        return open_href(Nudge(id=7, title="t", href=value))

    assert href("/chat?c=abc") == "/chat?c=abc&nudge=7"
    assert href("/chat?conversation=abc") == "/chat?c=abc&nudge=7"  # reminders set before the page read ``c``
    assert href("/meetings") == "/meetings?nudge=7" and href("") == "/digest?nudge=7"
    assert href("/needs?item=action:1:x") == "/needs?item=action%3A1%3Ax&nudge=7"
    assert href("https://meet.google.com/a?b=1") == "https://meet.google.com/a?b=1"  # not ours: as it is
