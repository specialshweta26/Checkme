"""Goal reflect against a real Postgres: proposals wait for the user, accept applies one, and it runs once a week.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_goals_db import _client
from tests.test_thread_goal_db import _session
from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


@pytest.fixture(autouse=True)
def _no_budget(monkeypatch):
    async def never(db, user_id):
        return False

    monkeypatch.setattr("app.agent.meter.over_budget", never)


async def test_proposals_wait_then_accept_and_weekly(factory):
    from app.goals import reflect, service
    from app.models import ChatMessage, LoopState

    user, _ = await _user_with_agents(factory)
    sid = await _session(factory, user)
    now = datetime.now(timezone.utc)
    async with factory() as db:
        ship = await service.add_goal(db, user.id, "Ship the mobile app")
        db.add(ChatMessage(session_id=sid, user_id=user.id, role="user", content="We shipped the mobile app today!", meta={}))
        db.add(LoopState(user_id=user.id, enabled=True, settings={}, ticks=0, error=""))
        await db.commit()
    calls = []

    async def model(prompt):
        if "We shipped the mobile app today!" not in prompt:  # other users in the shared test database
            return json.dumps({"changes": []})
        calls.append(prompt)
        return json.dumps({"changes": [{"op": "done", "goal": ship.short_id, "why": "You said it shipped"},
                                       {"op": "add", "text": "Grow to 1,000 users", "why": "You asked about growth twice"}]})

    await reflect.run_due(factory, now, model=model)
    await reflect.run_due(factory, now + timedelta(days=1), model=model)  # weekly: not again tomorrow
    assert len(calls) == 1
    async with _client(factory, user) as client:
        goals = (await client.get("/api/goals")).json()["goals"]
        assert {g["status"] for g in goals if g["text"] == "Ship the mobile app"} == {"active"}  # nothing applied yet
        assert any(g["status"] == "proposed" and g["source"] == "reflect" for g in goals)
        props = (await client.get("/api/goals/proposals")).json()["proposals"]
        assert [p["op"] for p in props] == ["done"] and props[0]["goal_text"] == "Ship the mobile app"
        r = await client.post(f"/api/goals/proposals/{props[0]['id']}/accept")
        assert r.json()["goal"]["status"] == "done"
        assert (await client.post(f"/api/goals/proposals/{props[0]['id']}/accept")).status_code == 400
        assert (await client.get("/api/goals/proposals")).json()["proposals"] == []
