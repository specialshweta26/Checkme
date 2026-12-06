"""Meeting assistant (docs/MEETINGS.md): wake phrase, transcript order and retries, notes parsing, calendar reading."""

from __future__ import annotations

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

    monkeypatch.setattr(inbox, "mail_connectors", fake_connectors)
    events, connected = await service.upcoming(None, SimpleNamespace(id="u"))
    assert connected is True
    assert [e["event_id"] for e in events] == ["e1"]
    assert events[0]["calendar"] == "work"
    assert good.calls[0][0] == "list_events" and set(good.calls[0][1]) >= {"start", "end"}


def test_events_of_accepts_wrapped_results():
    assert service._events_of('{"events": [{"title": "a"}]}') == [{"title": "a"}]
    assert service._events_of({"result": {"events": [{"title": "b"}]}}) == [{"title": "b"}]
    assert service._events_of("nope") == []


def test_event_lines():
    text = service.event_lines({"title": "QBR", "start": "Mon 10:00", "attendees": ["a@x.com", "b@y.com"]})
    assert "Title: QBR" in text and "Attendees: a@x.com, b@y.com" in text
