"""Auto-join against a real Postgres, with a fake calendar and bot runner: the setting, planning a bot for a meeting
about to start, and never sending one again after a cancel.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_meeting_bot_db import _client, runner  # noqa: F401 - fixtures used by name
from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


def _calendar(monkeypatch, minutes=5):
    from app.meetings import service

    start = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    event = {"event_id": "evt-1", "title": "Weekly sync", "join_url": "https://meet.google.com/abc-defg-hij",
             "start_iso": start.isoformat(), "end_iso": (start + timedelta(minutes=30)).isoformat(), "start": "soon"}  # fmt: skip

    async def upcoming(db, user, hours=36):
        return [dict(event)], True, []

    monkeypatch.setattr(service, "upcoming", upcoming)
    return event


async def test_auto_join_plans_a_bot_once_and_respects_a_cancel(factory, runner, monkeypatch):  # noqa: F811
    from sqlalchemy import select

    from app.meetings import autojoin
    from app.models import Meeting, User

    user, _ = await _user_with_agents(factory)
    _calendar(monkeypatch)
    async with _client(factory, user, monkeypatch) as c:
        r = await c.put("/api/meetings/bot/auto", json={"on": True})
        assert r.json() == {"on": True}

        assert await autojoin.tick() == 1
        assert await autojoin.tick() == 0  # already has its bot
        async with factory() as db:
            m = (await db.execute(select(Meeting).where(Meeting.user_id == user.id))).scalar_one()
        assert m.bot["state"] == "scheduled" and m.bot["auto"] and m.bot["event_key"] == "evt-1"

        up = (await c.get("/api/meetings/upcoming")).json()
        assert up["auto_join"] and up["events"][0]["bot"]["state"] == "scheduled"
        assert up["events"][0]["bot_meeting_id"] == str(m.id)

        r = await c.post(f"/api/meetings/{m.id}/bot/stop")
        assert r.status_code == 200
        assert await autojoin.tick() == 0  # cancelled: never sent again
        up = (await c.get("/api/meetings/upcoming")).json()
        assert up["events"][0]["skipped"] and up["events"][0]["bot"] is None

        await c.post("/api/meetings/bot/skip", json={"key": "evt-1", "skip": False})
        assert await autojoin.tick() == 1  # included again

        await c.put("/api/meetings/bot/auto", json={"on": False})
        async with factory() as db:
            assert not autojoin.is_on(await db.get(User, user.id))


async def test_a_manual_bot_for_the_event_stops_auto_join_doubling_it(factory, runner, monkeypatch):  # noqa: F811
    from app.meetings import autojoin

    user, _ = await _user_with_agents(factory)
    event = _calendar(monkeypatch, minutes=30)
    async with _client(factory, user, monkeypatch) as c:
        await c.put("/api/meetings/bot/auto", json={"on": True, "consent": True})
        r = await c.post("/api/meetings/bot", json={"join_url": event["join_url"], "consent": True, "at": event["start_iso"],
                                                    "event_key": "evt-1"})  # fmt: skip
        assert r.json()["bot"]["state"] == "scheduled"
    _calendar(monkeypatch, minutes=5)
    assert await autojoin.tick() == 0


async def test_a_failed_bot_shows_on_the_event_and_can_be_sent_again(factory, runner, monkeypatch):  # noqa: F811
    from sqlalchemy import select

    from app.meetings import autojoin
    from app.models import Meeting

    user, _ = await _user_with_agents(factory)
    event = _calendar(monkeypatch)
    async with _client(factory, user, monkeypatch) as c:
        await c.put("/api/meetings/bot/auto", json={"on": True})
        assert await autojoin.tick() == 1
        async with factory() as db:
            m = (await db.execute(select(Meeting).where(Meeting.user_id == user.id))).scalar_one()
            m.bot = {**m.bot, "state": "failed", "note": "E2B: quota exceeded."}
            m.status = "done"
            await db.commit()
        up = (await c.get("/api/meetings/upcoming")).json()["events"][0]
        assert up["bot"]["state"] == "failed" and up["bot"]["note"] == "E2B: quota exceeded."
        assert await autojoin.tick() == 0  # no retry loop on its own

        r = await c.post("/api/meetings/bot", json={"join_url": event["join_url"], "event_key": "evt-1"})
        assert r.status_code == 200, r.text
        up = (await c.get("/api/meetings/upcoming")).json()["events"][0]
        assert up["bot"]["state"] != "failed" and up["bot_meeting_id"] == r.json()["id"]
