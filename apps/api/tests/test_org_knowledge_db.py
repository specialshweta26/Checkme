"""Knowledge bases against Postgres (docs/ORG_KNOWLEDGE.md): a personal one is the owner's alone, a team's is searched
by every member and changed only by team owners and admins, and the key never comes back. Memoryx is faked."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


@pytest.fixture
async def env(monkeypatch):
    import httpx
    from fastapi import FastAPI
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.db import get_db
    from app.deps import current_user
    from app.models import Base, Team, TeamMember, User
    from app.org_knowledge import routes, service

    engine = create_async_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS suspended_at TIMESTAMPTZ"))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    tag = uuid.uuid4().hex[:8]
    async with factory() as ses:
        people = {n: User(email=f"kb-{n}-{tag}@example.com", display_name=n.title(), primary_provider="email") for n in ("ana", "ben", "cy")}
        ses.add_all(people.values())
        await ses.flush()
        team = Team(name=f"Ops {tag}", owner_id=people["ana"].id)
        ses.add(team)
        await ses.flush()
        ses.add_all([TeamMember(team_id=team.id, user_id=people["ana"].id, role="owner"),
                     TeamMember(team_id=team.id, user_id=people["ben"].id, role="member")])  # fmt: skip
        await ses.commit()

    async def fake_test(db, row, *, transport=None):
        return {"ok": True, "project": "Handbook"}

    async def fake_search(db, row, query, *, limit=5, transport=None):
        return {"source": row.name, "passages": [{"title": "Leave", "path": "hr/leave.pdf", "snippet": query}], "wiki": [], "facts": [], "errors": []}

    monkeypatch.setattr(service, "test", fake_test)
    monkeypatch.setattr(service, "search", fake_search)

    async def db():
        async with factory() as ses:
            yield ses

    clients = {}
    for name, person in people.items():
        app = FastAPI()
        app.include_router(routes.router, prefix="/api")
        app.dependency_overrides[get_db] = db
        app.dependency_overrides[current_user] = (lambda p: (lambda: p))(person)
        clients[name] = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    yield {"c": clients, "people": people, "team": team, "factory": factory}
    for c in clients.values():
        await c.aclose()
    async with factory() as ses:
        await ses.execute(text("DELETE FROM teams WHERE id = :i"), {"i": team.id})
        for p in people.values():
            await ses.execute(text("DELETE FROM users WHERE id = :i"), {"i": p.id})
        await ses.commit()
    await engine.dispose()


BODY = {"name": "Company handbook", "base_url": "https://memoryx.example.com/api/v1/agent", "project_id": "ws_1", "api_key": "lwk_secret"}


async def test_personal_and_team_knowledge_bases(env):
    ana, ben, cy = env["c"]["ana"], env["c"]["ben"], env["c"]["cy"]
    team_id = str(env["team"].id)

    mine = await ana.post("/api/knowledge-bases", json=BODY)
    assert mine.status_code == 200, mine.text
    assert mine.json()["base_url"] == "https://memoryx.example.com" and mine.json()["test"]["ok"] is True
    assert "lwk_secret" not in mine.text

    # Only owners and admins link one for the team.
    assert (await ben.post("/api/knowledge-bases", json={**BODY, "team_id": team_id})).status_code == 400
    shared = await ana.post("/api/knowledge-bases", json={**BODY, "name": "Ops SOPs", "team_id": team_id})
    assert shared.status_code == 200, shared.text

    listed = (await ben.get("/api/knowledge-bases")).json()
    names = {k["name"]: k for k in listed["knowledge_bases"]}
    assert set(names) == {"Ops SOPs"} and names["Ops SOPs"]["can_manage"] is False and listed["teams"] == []
    assert (await cy.get("/api/knowledge-bases")).json()["knowledge_bases"] == []

    kb = names["Ops SOPs"]["id"]
    assert (await ben.post(f"/api/knowledge-bases/{kb}/search", json={"query": "leave"})).json()["passages"][0]["path"] == "hr/leave.pdf"
    assert (await ben.patch(f"/api/knowledge-bases/{kb}", json={"name": "x"})).status_code == 403
    assert (await cy.post(f"/api/knowledge-bases/{kb}/search", json={"query": "leave"})).status_code == 404
    assert (await ben.delete(f"/api/knowledge-bases/{mine.json()['id']}")).status_code == 404

    renamed = await ana.patch(f"/api/knowledge-bases/{kb}", json={"name": "Ops handbook", "enabled": False})
    assert renamed.json()["name"] == "Ops handbook" and renamed.json()["enabled"] is False


async def test_agents_get_only_enabled_bases_they_may_read(env):
    from app.org_knowledge.service import for_user

    ana = env["c"]["ana"]
    await ana.post("/api/knowledge-bases", json={**BODY, "team_id": str(env["team"].id)})
    off = (await ana.post("/api/knowledge-bases", json={**BODY, "name": "Old wiki"})).json()
    await ana.patch(f"/api/knowledge-bases/{off['id']}", json={"enabled": False})
    async with env["factory"]() as ses:
        assert list(await for_user(ses, env["people"]["ben"])) == ["company-handbook"]
        assert list(await for_user(ses, env["people"]["cy"])) == []
        assert list(await for_user(ses, env["people"]["ana"])) == ["company-handbook"]
