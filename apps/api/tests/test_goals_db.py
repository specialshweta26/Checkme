"""Goals against a real Postgres: per user, at most 12 active, duplicates fold, finish and retire, proposals wait for
accept, and the API answers only for the signed-in user.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import os

import httpx
import pytest
from fastapi import FastAPI

from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


def _client(factory, user):
    from app.db import get_db
    from app.deps import current_user
    from app.goals.routes import router

    app = FastAPI()
    app.include_router(router, prefix="/api")

    async def db_dep():
        async with factory() as db:
            yield db

    app.dependency_overrides[get_db] = db_dep
    app.dependency_overrides[current_user] = lambda: user
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app.test")


async def test_goals_api_per_user_limit_and_status(factory):
    from app.goals import service

    a, _ = await _user_with_agents(factory)
    b, _ = await _user_with_agents(factory)
    async with _client(factory, a) as client:
        r = await client.post("/api/goals", json={"text": "Ship the mobile app"})
        assert r.status_code == 200
        gid = r.json()["id"]
        again = await client.post("/api/goals", json={"text": "ship the MOBILE app"})
        assert again.json()["id"] == gid  # same words fold into one goal
        for i in range(service.MAX_ACTIVE - 1):
            assert (await client.post("/api/goals", json={"text": f"Goal {i}"})).status_code == 200
        full = await client.post("/api/goals", json={"text": "One too many"})
        assert full.status_code == 400
        done = await client.patch(f"/api/goals/{gid}", json={"status": "done"})
        assert done.json()["status"] == "done"
        assert (await client.post("/api/goals", json={"text": "Now there is room"})).status_code == 200
        listed = (await client.get("/api/goals")).json()["goals"]
        assert gid not in {g["id"] for g in listed}
        assert gid in {g["id"] for g in (await client.get("/api/goals?all=true")).json()["goals"]}
        assert (await client.patch(f"/api/goals/{gid}", json={"status": "nope"})).status_code == 400
    async with _client(factory, b) as client:
        assert (await client.get("/api/goals")).json()["goals"] == []
        assert (await client.patch(f"/api/goals/{gid}", json={"status": "retired"})).status_code == 404


async def test_proposed_goal_waits_for_accept_and_stays_out_of_context(factory):
    from app.goals import service

    user, _ = await _user_with_agents(factory)
    async with factory() as db:
        live = await service.add_goal(db, user.id, "Run a marathon")
        prop = await service.add_goal(db, user.id, "Move to Berlin", source="agent", status="proposed", note="said so")
        block = service.context_block(await service.list_goals(db, user.id, ("active",)))
        assert live.short_id in block and "Berlin" not in block
        accepted = await service.update_goal(db, user.id, prop.short_id, status="active")
        assert accepted.status == "active"
        block = service.context_block(await service.list_goals(db, user.id, ("active",)))
        assert "Berlin" in block
