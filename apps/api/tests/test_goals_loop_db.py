"""The background loop against a real Postgres: one lease per user, no model call when nothing changed, notes and
plan cards (never actions) from the model's decisions, and the mark moves only when a tick succeeds.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


@pytest.fixture(autouse=True)
def _no_budget(monkeypatch):
    async def never(db, user_id):
        return False

    monkeypatch.setattr("app.agent.meter.over_budget", never)


async def _setup(factory, now):
    from app.goals import loop, service
    from app.models import InboxItem

    user, _ = await _user_with_agents(factory)
    async with factory() as db:
        goal = await service.add_goal(db, user.id, "Close the Acme deal")
        await loop.ensure_states(db)
    return user, goal


async def _mail(factory, user, when):
    from app.models import InboxItem

    async with factory() as db:
        db.add(InboxItem(user_id=user.id, connector_id=uuid.uuid4(), message_id=f"m-{uuid.uuid4().hex[:8]}", sender="cfo@acme.test",
                         subject="Contract redlines", classification="reply", summary="They accept the price", draft="",
                         created_at=when))  # fmt: skip
        await db.commit()


async def test_quiet_tick_calls_no_model_and_advances(factory):
    from app.goals import loop
    from app.models import LoopState

    now = datetime.now(timezone.utc)
    user, _ = await _setup(factory, now)
    calls = []

    async def model(prompt):
        calls.append(prompt)
        return "{}"

    out = await loop.tick_user(factory, user.id, now, model=model, calendar=None)
    assert out["ran"] and out["advanced"] and calls == []
    async with factory() as db:
        state = await db.get(LoopState, user.id)
        assert state.mark == now and state.lease_until is None
    again = await loop.tick_user(factory, user.id, now + timedelta(minutes=5), model=model, calendar=None)
    assert again == {"ran": False}  # not due for 15 minutes: ticks never stack


async def test_note_and_plan_card_and_mark_only_on_success(factory):
    from app.goals import loop
    from app.models import AgentJob, LoopNote, LoopState

    now = datetime.now(timezone.utc)
    user, goal = await _setup(factory, now)
    await _mail(factory, user, now - timedelta(minutes=5))

    async def broken(prompt):
        raise RuntimeError("model down")

    out = await loop.tick_user(factory, user.id, now, model=broken, calendar=None)
    assert out["error"]
    async with factory() as db:
        state = await db.get(LoopState, user.id)
        assert state.mark is None and "model down" in state.error  # the window is kept for the next tick

    async def model(prompt):
        assert "Contract redlines" in prompt
        return json.dumps({"decisions": [{"goal": goal.short_id, "decision": "escalate", "why": "CFO accepted",
                                          "note": "Acme's CFO accepted the price", "task": "Draft a reply confirming next steps"}]})

    later = now + timedelta(minutes=16)
    out = await loop.tick_user(factory, user.id, later, model=model, calendar=None)
    assert out["escalated"] == 1 and not out["error"]
    async with factory() as db:
        jobs = (await db.execute(select(AgentJob).where(AgentJob.user_id == user.id))).scalars().all()
        assert len(jobs) == 1 and jobs[0].status == "planned"  # waits for the user; nothing ran or was sent
        notes = (await db.execute(select(LoopNote).where(LoopNote.user_id == user.id))).scalars().all()
        assert [n.kind for n in notes] == ["escalate"]
        state = await db.get(LoopState, user.id)
        assert state.mark == later and state.error == ""
    # The same goal never gets a second open plan.
    await _mail(factory, user, later + timedelta(minutes=1))
    out = await loop.tick_user(factory, user.id, later + timedelta(minutes=20), model=model, calendar=None)
    async with factory() as db:
        assert len((await db.execute(select(AgentJob).where(AgentJob.user_id == user.id))).scalars().all()) == 1
