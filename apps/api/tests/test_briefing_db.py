"""The morning briefing against a real Postgres: lines come only from stored records, a quiet day is one line, and it
runs once per local day.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


async def test_buckets_from_records_and_once_a_day(factory):
    from app.goals import briefing
    from app.models import AgentJob, InboxItem, LoopNote, LoopState

    user, agents = await _user_with_agents(factory)
    now = datetime(2026, 12, 19, 2, 5, tzinfo=timezone.utc)  # 07:35 in Asia/Kolkata
    async with factory() as db:
        db.add(LoopState(user_id=user.id, enabled=True, settings={}, ticks=0, error=""))
        db.add(AgentJob(user_id=user.id, title="Weekly sales report", prompt="x", status="done", finished_at=now - timedelta(hours=3), meta={}))
        db.add(AgentJob(user_id=user.id, title="Draft reply to Acme", prompt="x", status="planned", meta={}))
        db.add(InboxItem(user_id=user.id, connector_id=uuid.uuid4(), message_id="m1", sender="ceo@acme.test", subject="Board deck",
                         classification="reply", summary="", draft="", alert_reason="key_contact", alert_state="new",
                         created_at=now - timedelta(hours=2)))  # fmt: skip
        await db.commit()
    assert await briefing.run_due(factory, now) >= 1
    await briefing.run_due(factory, now + timedelta(minutes=30))  # once a day: no second briefing for this user
    async with factory() as db:
        mine = (await db.execute(select(LoopNote).where(LoopNote.user_id == user.id, LoopNote.kind == "briefing"))).scalars().all()
        assert len(mine) == 1
    async with factory() as db:
        note = await briefing.latest(db, user.id)
        data = briefing.serialize(note)
        texts = {b: [line["text"] for line in data["buckets"][b]] for b in briefing.BUCKETS}
        assert texts["highlights"] == ["Finished: Weekly sales report"]
        assert texts["actions"] == ["Plan waiting for your OK: Draft reply to Acme"]
        assert texts["mentions"] == ["ceo@acme.test: Board deck (Key contact)"]
        assert not data["quiet"] and data["date"] == "2026-12-19"
        state = await db.get(LoopState, user.id)
        assert state.settings["briefed_on"] == "2026-12-19"


async def test_quiet_day(factory):
    from app.goals import briefing

    user, _ = await _user_with_agents(factory)
    now = datetime.now(timezone.utc)
    async with factory() as db:
        note = await briefing.make(db, user, now)
        data = briefing.serialize(note)
        assert data["quiet"] and data["greeting"] == briefing.QUIET
        assert all(data["buckets"][b] == [] for b in briefing.BUCKETS)
