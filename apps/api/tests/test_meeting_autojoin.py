"""Auto-join's pure parts: which calendar meetings get a bot, and the user's prefs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.meetings import autojoin

NOW = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)


def _ev(minutes: int, **kw) -> dict:
    start = NOW + timedelta(minutes=minutes)
    return {"event_id": kw.pop("event_id", f"e{minutes}"), "title": "Sync", "join_url": "https://meet.google.com/abc-defg-hij",
            "start_iso": start.isoformat(), "end_iso": (start + timedelta(minutes=30)).isoformat(), **kw}  # fmt: skip


def test_only_meetings_about_to_start_with_a_supported_link_get_a_bot():
    events = [
        _ev(5),  # soon: yes
        _ev(-10),  # under way: yes
        _ev(30),  # later: not yet
        _ev(-40),  # over (ended 10 minutes ago)
        _ev(3, event_id="nolink", join_url=None),
        _ev(3, event_id="other", join_url="https://example.com/room"),
    ]
    picked = autojoin.wanted(events, NOW, set(), set())
    assert [e["event_id"] for e, *_ in picked] == ["e5", "e-10"]
    assert picked[0][3] == "meet"


def test_skipped_and_taken_meetings_are_left_alone():
    events = [_ev(5), _ev(6)]
    assert autojoin.wanted(events, NOW, {"e5"}, {"e6"}) == []


def test_event_key_falls_back_to_title_and_start():
    assert autojoin.event_key({"event_id": "x1"}) == "x1"
    assert autojoin.event_key({"title": " Sync ", "start_iso": "2026-12-20T10:00:00+00:00"}) == "sync|2026-12-20T10:00:00+00:00"


def test_turning_on_needs_consent_and_skips_are_remembered():
    user = SimpleNamespace(meeting_prefs={})
    with pytest.raises(ValueError):
        autojoin.with_auto(user, True)
    user.meeting_prefs = autojoin.with_auto(user, True, consent=True)
    assert autojoin.is_on(user) and user.meeting_prefs["bot_auto_join_consent_at"]
    user.meeting_prefs = autojoin.with_skip(user, "e1")
    user.meeting_prefs = autojoin.with_skip(user, "e1")
    assert user.meeting_prefs["bot_skip"] == ["e1"]
    user.meeting_prefs = autojoin.with_skip(user, "e1", skip=False)
    assert user.meeting_prefs["bot_skip"] == []
    user.meeting_prefs = autojoin.with_auto(user, False)
    assert not autojoin.is_on(user)


def test_taken_keys_counts_meetings_with_any_bot():
    ms = [SimpleNamespace(bot={"state": "failed", "event_key": "a"}, event={}),
          SimpleNamespace(bot={"state": "scheduled"}, event={"event_id": "b"}),
          SimpleNamespace(bot={}, event={"event_id": "c"})]  # fmt: skip
    assert autojoin.taken_keys(ms) == {"a", "b"}
