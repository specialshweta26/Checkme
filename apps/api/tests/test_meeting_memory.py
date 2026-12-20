"""Meeting memory and briefs, the pure parts: the memory text, title topics, how related an earlier meeting is, and
the mail search."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from app.meetings import service


def _m(title, event=None, notes=None):
    return SimpleNamespace(title=title, event=event or {}, notes=notes or {"summary": "s"},
                           started_at=datetime(2026, 12, 1, tzinfo=timezone.utc), created_at=None)  # fmt: skip


def test_memory_text_says_what_who_and_outcomes():
    m = _m("Acme pricing", {"attendees": ["Asha Rao <asha@acme.com>", "bob@acme.com"]},
           {"summary": "Agreed on tiered pricing.", "decisions": ["Tier 2 at $40"],
            "action_items": [{"task": "Send deck", "owner": "Asha", "due": "Friday"}], "open_questions": ["Discount?"]})  # fmt: skip
    text = service.memory_text(m)
    assert text.startswith("Meeting “Acme pricing” on 01 Dec 2026 with Asha Rao, bob@acme.com: Agreed on tiered pricing.")
    assert "Decisions: Tier 2 at $40" in text and "Send deck (Asha, Friday)" in text and "Open questions: Discount?" in text


def test_topic_words_drop_filler():
    assert service.topic_words("Weekly sync: Acme pricing review") == ["acme", "pricing"]


def test_related_score_prefers_same_series_people_and_topic():
    event = {"event_id": "abc_20261220", "title": "Acme pricing", "attendees": ["asha@acme.com"]}
    same_series = _m("Something", {"event_id": "abc_20261213"})
    same_people = _m("Other", {"attendees": ["Asha <asha@acme.com>"]})
    same_topic = _m("Acme pricing follow-up")
    unrelated = _m("Dentist")
    scores = [service.related_score(event, m) for m in (same_series, same_people, same_topic, unrelated)]
    assert scores[0] >= 3 and scores[1] >= 1 and scores[2] >= 1 and scores[3] == 0


def test_mail_query_uses_topic_and_people():
    q = service.mail_query({"title": "Acme pricing", "organizer": "me@x.com", "attendees": ["me@x.com", "Asha <asha@acme.com>"]})
    assert q == "(acme OR pricing) (from:asha@acme.com OR to:asha@acme.com) newer_than:90d"
    assert service.mail_query({"title": "sync"}) == ""


def test_account_of_reads_google_list_accounts():
    from app.meetings.meetbot import account_of

    body = '["gaia.l.a.r",[["gaia.l.a",1,"Note Taker","notetaker.bot@example.com","https://lh3/x",1,1,0]]]'
    assert account_of(body) == "notetaker.bot@example.com"
    assert account_of('["gaia.l.a.r",[]]') == ""
