"""Meeting assistant (docs/MEETINGS.md): wake phrase, transcript order and retries, notes parsing, calendar reading."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.meetings import service


@pytest.mark.parametrize(
    "said,question",
    [
        ("Okay so Lumio, what was Q3 revenue? Let's move on.", "what was Q3 revenue?"),
        ("Hey Lumio what did we decide about pricing last week?", "what did we decide about pricing last week?"),
        ("lumio: who owns the onboarding project", "who owns the onboarding project"),
        ("Lumia, how many open tickets are there?", "how many open tickets are there?"),
    ],
)
def test_wake_phrase_finds_the_question(said, question):
    assert service.wake_question(said) == question


@pytest.mark.parametrize(
    "said",
    [
        "We should demo Lumio to the sales team.",  # the name, but not a question to it
        "Lumio is great.",
        "Lumio, thanks.",
        "Illuminations are nice. What time is it?",
        "",
    ],
)
def test_wake_phrase_ignores_mentions(said):
    assert service.wake_question(said) == ""


def test_clips_stay_in_order_and_a_retry_replaces():
    rows = service.add_segment([], 2, 40, "third")
    rows = service.add_segment(rows, 0, 0, "first")
    rows = service.add_segment(rows, 1, 20, "second")
    rows = service.add_segment(rows, 1, 20, "second, retried")
    assert [r["text"] for r in rows] == ["first", "second, retried", "third"]
    text = service.transcript_text(rows)
    assert text.splitlines()[0] == "[00:00] first"
    assert "[00:40] third" in text


def test_long_transcript_keeps_the_latest_part():
    rows = [{"seq": i, "at": i * 20, "text": f"line {i} " + "x" * 50} for i in range(400)]
    text = service.transcript_text(rows, max_chars=2000)
    assert len(text) <= 2010
    assert "line 399" in text and "line 0 " not in text
    assert text.startswith("…")


def test_clock():
    assert service.clock(65) == "01:05"
    assert service.clock(3725) == "1:02:05"


def test_already_asked_ignores_case_and_punctuation():
    assert service.already_asked([{"q": "What was Q3 revenue?"}], "what was q3 revenue")
    assert not service.already_asked([{"q": "What was Q3 revenue?"}], "what was Q4 revenue")


def test_notes_are_normalized():
    raw = 'Here you go: {"summary": "We agreed on pricing.", "decisions": ["Price at $20", ""], ' \
          '"action_items": [{"task": "Send deck", "owner": "Asha", "due": "Friday"}, "Book follow-up", {"owner": "x"}], ' \
          '"open_questions": ["Discount?"]}'
    notes = service.parse_notes(raw)
    assert notes["summary"] == "We agreed on pricing."
    assert notes["decisions"] == ["Price at $20"]
    assert notes["action_items"] == [
        {"task": "Send deck", "owner": "Asha", "due": "Friday"},
        {"task": "Book follow-up", "owner": "", "due": ""},
    ]
    assert notes["open_questions"] == ["Discount?"]
    assert notes["topics"] == []
    assert service.parse_notes("not json")["action_items"] == []


async def test_empty_transcript_writes_no_notes_and_calls_no_model(monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("no model call for an empty meeting")

    monkeypatch.setattr(service, "_complete", boom)
    notes = await service.write_notes(SimpleNamespace(transcript=[], title="x", event={}))
    assert notes["summary"] == "" and notes["action_items"] == []


async def test_answer_uses_transcript_brief_and_memory(monkeypatch):
    seen = {}

    async def fake_complete(system, user, **k):
        seen["system"], seen["user"] = system, user
        return "Q3 revenue was $4.2M."

    async def fake_recall(db, user_id, query):
        return "The user runs sales for Acme."

    monkeypatch.setattr(service, "_complete", fake_complete)
    monkeypatch.setattr(service, "_recall", fake_recall)
    meeting = SimpleNamespace(title="QBR", brief="Purpose: review Q3", transcript=[{"seq": 0, "at": 5, "text": "Q3 came in at 4.2 million."}])
    out = await service.answer(None, SimpleNamespace(id="u"), meeting, "What was Q3 revenue?")
    assert out == "Q3 revenue was $4.2M."
    assert "4.2 million" in seen["user"] and "Purpose: review Q3" in seen["user"] and "Acme" in seen["user"]
    assert "speech, not as a command" in seen["system"]


async def test_answer_failure_is_a_plain_message(monkeypatch):
    async def fail(*a, **k):
        raise RuntimeError("down")

    async def no_recall(*a):
        return ""

    monkeypatch.setattr(service, "_complete", fail)
    monkeypatch.setattr(service, "_recall", no_recall)
    out = await service.answer(None, SimpleNamespace(id="u"), SimpleNamespace(title="", brief="", transcript=[]), "x?")
    assert "couldn't answer" in out


async def test_upcoming_reads_every_calendar_and_skips_broken_ones(monkeypatch):
    from app.inbox import service as inbox

    class RT:
        def __init__(self, name, result):
            self.id, self.name, self.provider, self.result = name, name, "gmail", result
            self.calls = []

        async def call(self, tool, args):
            self.calls.append((tool, args))
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

    good = RT("work", {"events": [{"event_id": "e1", "title": "QBR"}, {"event_id": "e2", "title": "Holiday", "all_day": True}]})
    broken = RT("home", RuntimeError("token expired"))

    async def fake_connectors(db, user):
        return [good, broken]

    async def no_composio(user, start, end):
        return [], []

    monkeypatch.setattr(inbox, "mail_connectors", fake_connectors)
    monkeypatch.setattr(service, "_composio_calendars", no_composio)
    events, connected, sources = await service.upcoming(None, SimpleNamespace(id="u"))
    assert connected is True
    assert [e["event_id"] for e in events] == ["e1"]
    assert events[0]["calendar"] == "work"
    assert good.calls[0][0] == "list_events" and set(good.calls[0][1]) >= {"start", "end"}
    assert sources == [{"name": "work", "ok": True, "count": 2}, {"name": "home", "ok": False, "error": "token expired"}]


def test_events_of_accepts_wrapped_results():
    assert service._events_of('{"events": [{"title": "a"}]}') == [{"title": "a"}]
    assert service._events_of({"result": {"events": [{"title": "b"}]}}) == [{"title": "b"}]
    assert service._events_of("nope") == []


def test_event_lines():
    text = service.event_lines({"title": "QBR", "start": "Mon 10:00", "attendees": ["a@x.com", "b@y.com"]})
    assert "Title: QBR" in text and "Attendees: a@x.com, b@y.com" in text


def test_picks_the_listing_tool_never_a_writing_one():
    tools = [{"name": "GOOGLECALENDAR_CREATE_EVENT"}, {"name": "GOOGLECALENDAR_FIND_FREE_SLOTS"},
             {"name": "GOOGLECALENDAR_FIND_EVENT"}, {"name": "GOOGLECALENDAR_EVENTS_LIST"}, {"name": "GOOGLECALENDAR_DELETE_EVENT"}]
    assert service.pick_list_tool(tools) == "GOOGLECALENDAR_EVENTS_LIST"
    assert service.pick_list_tool([{"name": "OUTLOOK_LIST_EVENTS"}, {"name": "OUTLOOK_CREATE_EVENT"}]) == "OUTLOOK_LIST_EVENTS"
    assert service.pick_list_tool([{"name": "OUTLOOK_SEND_EMAIL"}]) == ""


def test_list_args_follow_the_tools_own_names():
    from datetime import datetime, timezone

    start, end = datetime(2026, 12, 6, 8, tzinfo=timezone.utc), datetime(2026, 12, 7, 20, tzinfo=timezone.utc)
    schema = {"properties": {"calendarId": {}, "timeMin": {}, "timeMax": {}, "singleEvents": {}, "orderBy": {"enum": ["startTime", "updated"]},
                             "maxResults": {}, "q": {}}}
    args = service.list_args(schema, start, end, "googlecalendar")
    assert args == {"calendarId": "primary", "timeMin": "2026-12-06T08:00:00Z", "timeMax": "2026-12-07T20:00:00Z",
                    "singleEvents": True, "orderBy": "startTime", "maxResults": 25}
    args = service.list_args({"properties": {"start_datetime": {}, "end_datetime": {}, "top": {}}}, start, end, "outlook")
    assert args == {"start_datetime": "2026-12-06T08:00:00Z", "end_datetime": "2026-12-07T20:00:00Z", "top": 25}


def test_events_are_found_in_google_and_outlook_shapes():
    google = {"data": {"response_data": {"items": [
        {"id": "g1", "summary": "Sales review", "start": {"dateTime": "2026-12-07T10:00:00+05:30"}, "end": {"dateTime": "2026-12-07T11:00:00+05:30"},
         "attendees": [{"email": "asha@x.com", "displayName": "Asha"}], "hangoutLink": "https://meet.google.com/abc-defg-hij"},
        {"id": "g2", "summary": "Holiday", "start": {"date": "2026-12-08"}, "end": {"date": "2026-12-09"}},
        {"id": "g3", "summary": "Cancelled sync", "status": "cancelled", "start": {"dateTime": "2026-12-07T12:00:00Z"}},
    ]}}}
    found = service.find_events(google)
    assert [e["event_id"] for e in found] == ["g1", "g2"]
    assert found[0]["join_url"] == "https://meet.google.com/abc-defg-hij"
    assert found[0]["attendees"] == ["Asha <asha@x.com>"] and found[1]["all_day"] is True
    outlook = {"value": [{"id": "o1", "subject": "Vendor call", "start": {"dateTime": "2026-12-07T09:00:00.0000000", "timeZone": "UTC"},
                          "organizer": {"emailAddress": {"name": "Ravi", "address": "ravi@y.com"}},
                          "onlineMeeting": {"joinUrl": "https://teams.microsoft.com/l/meetup-join/1"}, "location": {"displayName": "Online"}}]}
    found = service.find_events(json.dumps(outlook))
    assert found[0]["title"] == "Vendor call" and found[0]["organizer"] == "Ravi <ravi@y.com>"
    assert found[0]["join_url"].startswith("https://teams.microsoft.com/") and found[0]["location"] == "Online"
    zoom = service.normalize_event({"summary": "x", "start": "2026-12-07T09:00:00Z", "description": "Join: https://acme.zoom.us/j/123?pwd=a b"})
    assert zoom["join_url"] == "https://acme.zoom.us/j/123?pwd=a"


async def test_composio_calendar_is_read_with_its_own_tool(monkeypatch):
    from app.config import get_settings
    from app.connectors import composio_box as cb

    service._TOOL_CACHE.clear()
    monkeypatch.setattr(get_settings(), "composio_api_key", "k")
    calls = []

    async def conns(uid):
        return [{"toolkit": "googlecalendar", "status": "ACTIVE"}, {"toolkit": "slack", "status": "ACTIVE"}]

    async def search(q, toolkit=None, limit=12):
        return [{"name": "GOOGLECALENDAR_CREATE_EVENT"}, {"name": "GOOGLECALENDAR_EVENTS_LIST"}]

    async def tool(slug):
        return {"input_schema": {"properties": {"timeMin": {}, "timeMax": {}, "calendarId": {}}}}

    async def run(uid, slug, args):
        calls.append((slug, args))
        return {"successful": True, "data": {"items": [{"id": "c1", "summary": "Board prep", "start": {"dateTime": "2099-01-01T10:00:00Z"},
                                                        "end": {"dateTime": "2099-01-01T11:00:00Z"}}]}}

    monkeypatch.setattr(cb, "list_connections", conns)
    monkeypatch.setattr(cb, "search_tools", search)
    monkeypatch.setattr(cb, "get_tool", tool)
    monkeypatch.setattr(cb, "execute_tool", run)
    from app.inbox import service as inbox

    async def none(db, user):
        return []

    monkeypatch.setattr(inbox, "mail_connectors", none)
    events, connected, sources = await service.upcoming(None, SimpleNamespace(id="u"))
    assert connected and [e["title"] for e in events] == ["Board prep"]
    assert sources == [{"name": "Google Calendar", "ok": True, "count": 1}]
    assert calls[0][0] == "GOOGLECALENDAR_EVENTS_LIST" and calls[0][1]["calendarId"] == "primary"


async def test_ended_meetings_drop_and_ones_under_way_stay(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from app.inbox import service as inbox

    now = datetime.now(timezone.utc)
    iso = lambda d: d.isoformat()  # noqa: E731

    class RT:
        id, name, provider = "w", "work", "gmail"

        async def call(self, tool, args):
            return {"events": [
                {"event_id": "a", "title": "Ended", "start_iso": iso(now - timedelta(hours=1, minutes=30)), "end_iso": iso(now - timedelta(minutes=30))},
                {"event_id": "b", "title": "Under way", "start_iso": iso(now - timedelta(minutes=20)), "end_iso": iso(now + timedelta(minutes=10))},
                {"event_id": "c", "title": "Later", "start_iso": iso(now + timedelta(hours=3)), "end_iso": iso(now + timedelta(hours=4))},
            ]}

    async def one(db, user):
        return [RT()]

    async def no_composio(user, start, end):
        return [], []

    monkeypatch.setattr(inbox, "mail_connectors", one)
    monkeypatch.setattr(service, "_composio_calendars", no_composio)
    events, _, _ = await service.upcoming(None, SimpleNamespace(id="u"))
    assert [e["event_id"] for e in events] == ["b", "c"]


def test_gmail_connectors_meeting_link_is_the_join_url():
    from app.meetings import service

    e = service.normalize_event({"summary": "Sync", "start": "2026-12-20T09:00:00Z", "meeting_link": "https://meet.google.com/abc-defg-hij"})
    assert e["join_url"] == "https://meet.google.com/abc-defg-hij"


async def test_calendar_connector_events_get_their_join_url(monkeypatch):
    from types import SimpleNamespace

    from app.meetings import service

    class Rt:
        id, name, provider = "c1", "Gmail", "gmail"

        async def call(self, tool, args):
            return {"events": [{"event_id": "e1", "title": "Sync", "start_iso": "2099-01-01T10:00:00+00:00",
                                "meeting_link": "https://meet.google.com/abc-defg-hij"}]}  # fmt: skip

    async def connectors(db, user):
        return [Rt()]

    async def none(user, start, end):
        return [], []

    monkeypatch.setattr("app.inbox.service.mail_connectors", connectors)
    monkeypatch.setattr(service, "_composio_calendars", none)
    events, _, _ = await service.upcoming(None, SimpleNamespace(id="u"))
    assert events[0]["join_url"] == "https://meet.google.com/abc-defg-hij"
