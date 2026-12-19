"""Conversation goals against a real Postgres: set, meter, limit at the budget, lift by raising it, and only the
conversation's owner can see or change it.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import os

import pytest

from tests.test_goals_db import _client
from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


async def _session(factory, user):
    from app.models import ChatSession

    async with factory() as db:
        sess = ChatSession(user_id=user.id, title="t", state={})
        db.add(sess)
        await db.commit()
        return sess.id


async def test_budget_limits_then_raising_lifts(factory):
    from app.goals import thread

    user, _ = await _user_with_agents(factory)
    sid = await _session(factory, user)
    async with _client(factory, user) as client:
        r = await client.put(f"/api/goals/thread/{sid}", json={"objective": "Write the RFC", "budget_tokens": 1000})
        assert r.status_code == 200 and r.json()["goal"]["status"] == "active"
    async with factory() as db:
        await thread.add_usage(db, sid, 600)
        await thread.add_usage(db, sid, 600)
    async with factory() as db:
        goal = await thread.get(db, user.id, sid)
        assert goal.used_tokens == 1200 and goal.status == "budget_limited"
        assert thread.held_message(goal)
    async with _client(factory, user) as client:
        r = await client.patch(f"/api/goals/thread/{sid}", json={"budget_tokens": 5000})
        assert r.json()["goal"]["status"] == "active" and r.json()["goal"]["left_tokens"] == 3800
        r = await client.patch(f"/api/goals/thread/{sid}", json={"status": "paused"})
        assert r.json()["goal"]["status"] == "paused"
    async with factory() as db:
        await thread.add_usage(db, sid, 10_000)  # a paused goal isn't metered or held
        goal = await thread.get(db, user.id, sid)
        assert goal.used_tokens == 1200 and not thread.held_message(goal)


async def test_only_the_owner(factory):
    a, _ = await _user_with_agents(factory)
    b, _ = await _user_with_agents(factory)
    sid = await _session(factory, a)
    async with _client(factory, b) as client:
        assert (await client.get(f"/api/goals/thread/{sid}")).status_code == 404
        assert (await client.put(f"/api/goals/thread/{sid}", json={"objective": "x"})).status_code == 404
    async with _client(factory, a) as client:
        assert (await client.get(f"/api/goals/thread/{sid}")).json()["goal"] is None
        await client.put(f"/api/goals/thread/{sid}", json={"objective": "Plan the offsite"})
        assert (await client.delete(f"/api/goals/thread/{sid}")).json()["cleared"] is True
