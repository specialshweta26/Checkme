"""The task board against a real Postgres: ids per conversation, statuses, the agent can't approve its own card,
the user can delete, and only the owner sees it.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import os

import pytest

from tests.test_goals_db import _client
from tests.test_thread_goal_db import _session
from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


async def test_board_flow(factory):
    from app.goals import board

    user, _ = await _user_with_agents(factory)
    other, _ = await _user_with_agents(factory)
    sid = await _session(factory, user)
    sid2 = await _session(factory, user)
    async with _client(factory, user) as client:
        a = (await client.post(f"/api/goals/board/{sid}", json={"title": "Draft outline"})).json()
        b = (await client.post(f"/api/goals/board/{sid}", json={"title": "Send for review", "status": "awaiting_approval"})).json()
        assert (a["id"], b["id"]) == ("c1", "c2")
        assert (await client.post(f"/api/goals/board/{sid2}", json={"title": "Other chat"})).json()["id"] == "c1"
        assert (await client.post(f"/api/goals/board/{sid}", json={"title": "x", "status": "weird"})).status_code == 400
    async with factory() as db:
        card = await board.update_card(db, user.id, sid, "c1", by="agent", status="in_progress", notes="started")
        assert card.status == "in_progress" and card.notes == "started"
        with pytest.raises(board.BoardError):
            await board.update_card(db, user.id, sid, "c2", by="agent", status="ready")
        new = await board.add_card(db, user.id, sid, "Agent card", created_by="agent")
        assert new.short_id == "c3" and new.created_by == "agent"
    async with _client(factory, user) as client:
        r = await client.patch(f"/api/goals/board/{sid}/c2", json={"status": "ready"})
        assert r.json()["status"] == "ready"  # the user approves
        assert (await client.delete(f"/api/goals/board/{sid}/c3")).json()["deleted"] is True
        cards = (await client.get(f"/api/goals/board/{sid}")).json()["cards"]
        assert [c["id"] for c in cards] == ["c1", "c2"]
    async with _client(factory, other) as client:
        assert (await client.get(f"/api/goals/board/{sid}")).status_code == 404
        assert (await client.delete(f"/api/goals/board/{sid}/c1")).status_code == 404
