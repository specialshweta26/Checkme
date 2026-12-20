"""Meeting memory against a real Postgres: ending a meeting saves its notes to the user's memory (rewriting replaces
it), and a brief reads earlier related meetings and mail threads.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import os

import pytest

from tests.test_meeting_bot_db import _client
from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


async def _passages(factory, user_id):  # noqa: F811
    from sqlalchemy import select

    from app.models import MemoryPassage

    async with factory() as db:
        return (await db.execute(select(MemoryPassage).where(MemoryPassage.user_id == user_id, MemoryPassage.valid_to.is_(None)))).scalars().all()


async def test_ended_meeting_is_remembered_and_a_rewrite_replaces_it(factory, monkeypatch):  # noqa: F811
    from app.models import Meeting

    user, _ = await _user_with_agents(factory)
    async with factory() as db:
        m = Meeting(user_id=user.id, status="recording", title="Acme pricing", source="mic",
                    transcript=[{"seq": 1, "at": 0, "text": "We agreed tier two at forty dollars."}])  # fmt: skip
        db.add(m)
        await db.commit()
        mid = m.id
    async with _client(factory, user, monkeypatch) as c:
        r = (await c.post(f"/api/meetings/{mid}/end")).json()
        assert r["notes"]["summary"] == "Pricing agreed." and r["notes"]["memory_id"]
        texts = [p.text for p in await _passages(factory, user.id)]
        assert any(t.startswith("Meeting “Acme pricing”") and "Send deck (Asha)" in t for t in texts)
        from app.meetings import service

        async def other(system, user_text, **k):
            return '{"summary": "Pricing agreed at tier two.", "action_items": []}'

        monkeypatch.setattr(service, "_complete", other)
        r = (await c.post(f"/api/meetings/{mid}/notes")).json()
        assert r["notes"]["memory_id"]
        live = [p for p in await _passages(factory, user.id) if p.text.startswith("Meeting “Acme pricing”")]
        assert len(live) == 1 and "tier two" in live[0].text  # the rewrite replaced the first memory


async def test_brief_reads_earlier_meetings_and_mail(factory, monkeypatch):  # noqa: F811
    from app.meetings import service
    from app.models import Meeting

    user, _ = await _user_with_agents(factory)
    async with factory() as db:
        db.add(Meeting(user_id=user.id, status="done", title="Acme pricing kickoff",
                       notes={"summary": "Asked for a tiered quote.", "action_items": [{"task": "Send quote", "owner": "me", "due": ""}]}))
        db.add(Meeting(user_id=user.id, status="done", title="Dentist", notes={"summary": "Teeth."}))
        await db.commit()

    class Mail:
        provider = "gmail"

        async def call(self, tool, args):
            assert tool == "search_messages" and "acme" in args["query"]
            return {"messages": [{"thread_id": "t1", "subject": "Re: Acme quote", "from": "asha@acme.com", "snippet": "Can you do $38?"},
                                 {"thread_id": "t1", "subject": "Re: Acme quote", "from": "asha@acme.com", "snippet": "dup"}]}

    async def mailboxes(db, u):
        return [Mail()]

    seen = {}

    async def complete(system, body, **k):
        seen["body"] = body
        return "**Purpose** pricing"

    async def no_recall(*a):
        return ""

    monkeypatch.setattr("app.inbox.service.mail_connectors", mailboxes)
    monkeypatch.setattr(service, "_complete", complete)
    monkeypatch.setattr(service, "_recall", no_recall)
    async with factory() as db:
        brief = await service.make_brief(db, user, {"title": "Acme pricing", "attendees": []})
    assert "Asked for a tiered quote" in seen["body"] and "Send quote (me)" in seen["body"]
    assert "Dentist" not in seen["body"]
    assert "Re: Acme quote: Can you do $38?" in seen["body"] and "dup" not in seen["body"]
    assert brief.endswith("_Sources: 1 earlier meeting, 1 email thread._")
