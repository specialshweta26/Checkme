"""Knowledge bases against Postgres (docs/ORG_KNOWLEDGE.md): a personal one is the owner's alone, a team's is searched
by every member and changed only by team owners and admins, and the key never comes back. Memoryx is faked."""

from __future__ import annotations

import asyncio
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

    kinds = {"kind": "service"}

    async def fake_kind(row, *, transport=None):
        return kinds["kind"]

    monkeypatch.setattr(service, "key_kind", fake_kind)
    monkeypatch.setattr(service, "test", fake_test)
    monkeypatch.setattr(service, "search", fake_search)

    async def db():
        async with factory() as ses:
            yield ses

    clients = {}
    for name, person in people.items():
        app = FastAPI()
        app.include_router(routes.router, prefix="/api")
        app.include_router(routes.providers_router, prefix="/api")
        app.dependency_overrides[get_db] = db
        app.dependency_overrides[current_user] = (lambda p: (lambda: p))(person)
        clients[name] = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    yield {"c": clients, "people": people, "team": team, "factory": factory, "kinds": kinds}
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


async def test_a_team_link_refuses_a_personal_key_and_keeps_the_old_one(env):
    ana, team_id = env["c"]["ana"], str(env["team"].id)
    good = (await ana.post("/api/knowledge-bases", json={**BODY, "team_id": team_id})).json()
    env["kinds"]["kind"] = "personal"
    refused = await ana.post("/api/knowledge-bases", json={**BODY, "name": "Mine", "team_id": team_id})
    assert refused.status_code == 400 and "service key" in refused.text
    assert (await ana.patch(f"/api/knowledge-bases/{good['id']}", json={"api_key": "lwk_other", "name": "Changed"})).status_code == 400
    listed = (await ana.get("/api/knowledge-bases")).json()["knowledge_bases"]
    assert [k["name"] for k in listed] == ["Company handbook"]  # nothing was saved
    assert (await ana.post("/api/knowledge-bases", json={**BODY, "name": "Only me"})).status_code == 200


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


async def test_memory_provider_default_and_per_agent(env, monkeypatch):
    import asyncio

    from app.agents.service import ensure_default_agent
    from app.models import WorkspaceAgent
    from app.org_knowledge import agent_memory, service

    ana = env["c"]["ana"]
    kb = (await ana.post("/api/knowledge-bases", json=BODY)).json()
    other = (await ana.post("/api/knowledge-bases", json={**BODY, "name": "Second"})).json()
    async with env["factory"]() as ses:
        user = env["people"]["ana"]
        chief = await ensure_default_agent(ses, user)
        helper = WorkspaceAgent(user_id=user.id, name="Helper")
        ses.add(helper)
        await ses.commit()
        chief_id, helper_id = str(chief.id), str(helper.id)

    got = (await ana.get("/api/memory-providers")).json()
    assert got["default"] == "lumio" and got["agents"] == {} and {o["name"] for o in got["options"]} == {"Company handbook", "Second"}

    # Someone else's knowledge base can't be chosen.
    assert (await env["c"]["cy"].put("/api/memory-providers", json={"default": kb["id"]})).status_code == 400
    assert (await ana.put("/api/memory-providers", json={"agents": {str(uuid.uuid4()): "lumio"}})).status_code == 400

    out = (await ana.put("/api/memory-providers", json={"default": kb["id"], "agents": {helper_id: "lumio"}})).json()
    assert out == {"default": kb["id"], "agents": {helper_id: "lumio"}}

    calls: list[tuple] = []

    async def fake_call(row, method, path, body=None, *, transport=None):
        calls.append((row.name, method, path, body))
        if path.endswith("/context"):
            return {"ok": True, "result": {"context": "Prefers short answers.\nWorks from Pune."}}
        if path.endswith("/memories/search"):
            return {"memories": [{"id": 7, "content": "Works from Pune"}, {"id": 8, "content": "Likes tea"}]}
        return {"ok": True}

    monkeypatch.setattr(service, "call", fake_call)
    async with env["factory"]() as ses:
        user = env["people"]["ana"]
        assert (await agent_memory.provider_for(ses, user, chief_id)).name == "Company handbook"
        assert await agent_memory.provider_for(ses, user, helper_id) is None  # its own choice: Lumio only
        text = await agent_memory.recall(ses, user, chief_id, "where do I work?")
        assert "Pune" in text and calls[-1][3]["userId"] == str(user.id)
        merged = agent_memory.merge("Works from Pune.", text, "Company handbook")
        assert "From Company handbook (Memoryx)" in merged and "Prefers short answers." in merged

        await agent_memory.capture_turn(ses, user, chief_id, "I moved to Pune", "Noted.", "s1")
        await agent_memory.save(ses, user, chief_id, "Prefers short answers")
        await agent_memory.capture_turn(ses, user, helper_id, "hi", "hello")  # Lumio only: nothing sent
        await agent_memory.forget(ses, user, chief_id, "pune", wait=True)
        await asyncio.sleep(0.05)

    posted = [c for c in calls if c[2].endswith("/memories") and c[1] == "POST"]
    assert len(posted) == 2
    assert posted[0][3]["messages"][0]["content"] == "I moved to Pune" and posted[0][3]["infer"] is True
    assert posted[1][3]["content"] == "Prefers short answers" and posted[1][3]["infer"] is False
    deleted = [c for c in calls if c[1] == "DELETE"]
    assert len(deleted) == 1 and "/memories/7" in deleted[0][2]

    # Turning the knowledge base off, or unlinking it, falls back to Lumio.
    await ana.patch(f"/api/knowledge-bases/{kb['id']}", json={"enabled": False})
    async with env["factory"]() as ses:
        assert await agent_memory.provider_for(ses, env["people"]["ana"], chief_id) is None
    await ana.delete(f"/api/knowledge-bases/{kb['id']}")
    assert (await ana.get("/api/memory-providers")).json()["default"] == "lumio"
    assert (await ana.put("/api/memory-providers", json={"default": other["id"]})).status_code == 200


async def test_recall_never_waits_long_or_fails_the_reply(env, monkeypatch):
    import asyncio

    from app.org_knowledge import agent_memory, service

    ana = env["c"]["ana"]
    kb = (await ana.post("/api/knowledge-bases", json=BODY)).json()
    await ana.put("/api/memory-providers", json={"default": kb["id"]})

    async def slow(*a, **k):
        await asyncio.sleep(10)

    async def broken(*a, **k):
        raise service.KnowledgeError("down")

    monkeypatch.setattr(agent_memory, "RECALL_TIMEOUT_S", 0.2)
    async with env["factory"]() as ses:
        monkeypatch.setattr(service, "call", slow)
        assert await agent_memory.recall(ses, env["people"]["ana"], None, "hello") == ""
        monkeypatch.setattr(service, "call", broken)
        assert await agent_memory.recall(ses, env["people"]["ana"], None, "hello") == ""


async def test_the_brain_view_is_the_users_own(env, monkeypatch):
    """What goes to Memoryx is tested in tests/test_memoryx_sync_db.py."""
    from app.org_knowledge import service

    ana = env["c"]["ana"]
    kb = (await ana.post("/api/knowledge-bases", json=BODY)).json()

    async def fake_call(row, method, path, body=None, *, transport=None):
        if method == "GET" and "/memories/5?" in path:
            return {"memory": {"id": 5, "content": "x", "userId": f"eu:usr_1:{env['people']['ana'].id}"}}
        return {"projects": [{"id": BODY["project_id"], "name": "x"}]} if path.endswith("/projects") else {"ok": True}

    monkeypatch.setattr(service, "call", fake_call)
    # The Brain view and deleting a memory go through the user's own knowledge base only.
    assert (await ana.get(f"/api/knowledge-bases/{kb['id']}/brain")).status_code == 200
    assert (await env["c"]["cy"].get(f"/api/knowledge-bases/{kb['id']}/brain")).status_code == 404
    assert (await ana.delete(f"/api/knowledge-bases/{kb['id']}/memories/5")).json() == {"ok": True}


def _memoryx(monkeypatch, *, kind="service", scopes=None, projects=(("ws_1", "Handbook"),), refuse=""):
    """Memoryx's own answers about a key: GET /api/v1/auth/me and GET /projects."""
    from app.org_knowledge import service

    seen = []

    async def call(row, method, path, body=None, *, transport=None, prefix=service.AGENT_PATH):
        seen.append((row.base_url, method, prefix + path))
        if refuse:
            raise service.KnowledgeError(refuse)
        if path == service.ME_PATH:
            return {"ok": True, "key": {"id": "key_1", "kind": kind, "scopes": scopes, "projectIds": []}}
        return {"ok": True, "projects": [{"id": i, "name": n} for i, n in projects]}

    monkeypatch.setattr(service, "call", call)
    return seen


CONNECT = {"base_url": "https://memoryx.example.com/", "api_key": "lwk_secret"}
URL_CONNECT = "/api/memory-providers/connect"


async def test_memory_is_connected_in_one_step_with_only_an_address_and_a_key(env, monkeypatch):
    ana, ben = env["c"]["ana"], env["c"]["ben"]
    seen = _memoryx(monkeypatch, scopes=["memory:read", "memory:write"])
    r = await ana.post(URL_CONNECT, json=CONNECT)
    out = r.json()
    assert r.status_code == 200 and out["default"] == out["connected"] and out["documents"] is False and out["personal_key"] is False
    assert "lwk_secret" not in r.text and {m for _, m, _ in seen} == {"GET"}  # checking writes nothing to Memoryx
    rows = (await ana.get("/api/knowledge-bases")).json()["knowledge_bases"]
    assert [(k["id"], k["name"], k["project_id"], k["team_id"]) for k in rows] == [(out["connected"], "Handbook", "ws_1", None)]
    # It is hers alone.
    assert (await ben.get("/api/knowledge-bases")).json()["knowledge_bases"] == []
    assert (await ben.get("/api/memory-providers")).json()["default"] == "lumio"
    # A new key for the same project updates the link, keeps its name and turns it on again.
    await ana.patch(f"/api/knowledge-bases/{out['connected']}", json={"name": "Mine", "enabled": False})
    again = (await ana.post(URL_CONNECT, json={**CONNECT, "api_key": "lwk_new"})).json()
    rows = (await ana.get("/api/knowledge-bases")).json()["knowledge_bases"]
    assert again["connected"] == out["connected"] and [(k["name"], k["enabled"]) for k in rows] == [("Mine", True)]


async def test_connecting_asks_for_a_project_only_when_the_key_opens_several(env, monkeypatch):
    ana = env["c"]["ana"]
    _memoryx(monkeypatch, projects=(("ws_1", "Handbook"), ("ws_2", "Private")))
    out = (await ana.post(URL_CONNECT, json=CONNECT)).json()
    assert out == {"projects": [{"id": "ws_1", "name": "Handbook"}, {"id": "ws_2", "name": "Private"}]}
    assert (await ana.get("/api/knowledge-bases")).json()["knowledge_bases"] == []  # nothing stored yet
    assert (await ana.post(URL_CONNECT, json={**CONNECT, "project_id": "ws_9"})).status_code == 400
    out = (await ana.post(URL_CONNECT, json={**CONNECT, "project_id": "ws_2"})).json()
    rows = (await ana.get("/api/knowledge-bases")).json()["knowledge_bases"]
    assert [(k["id"], k["project_id"]) for k in rows] == [(out["default"], "ws_2")]


@pytest.mark.parametrize(
    ("memoryx", "body", "why"),
    [
        ({"scopes": ["memory:read", "knowledge:read"]}, {}, "Write memory"),
        ({"scopes": ["knowledge:read"]}, {}, "Read memory or Write memory"),
        ({"kind": ""}, {}, "what kind of key"),
        ({"projects": ()}, {}, "can't open any project"),
        ({"refuse": "Memoryx refused the key."}, {}, "refused the key"),
        ({}, {"api_key": ""}, "Paste a Memoryx service key"),
        ({}, {"base_url": "http://localhost:8080"}, "https://"),
    ],
)
async def test_a_key_that_cant_hold_memory_is_refused_and_nothing_is_stored(env, monkeypatch, memoryx, body, why):
    ana = env["c"]["ana"]
    _memoryx(monkeypatch, **memoryx)
    r = await ana.post(URL_CONNECT, json={**CONNECT, **body})
    assert r.status_code == 400 and why in r.json()["detail"]
    assert (await ana.get("/api/knowledge-bases")).json()["knowledge_bases"] == []
    assert (await ana.get("/api/memory-providers")).json()["default"] == "lumio"


async def test_a_personal_key_connects_and_says_so(env, monkeypatch):
    _memoryx(monkeypatch, kind="personal")
    out = (await env["c"]["ana"].post(URL_CONNECT, json=CONNECT)).json()
    assert out["personal_key"] is True and out["documents"] is True and out["default"] == out["connected"]


async def test_an_owner_connects_memoryx_for_the_team_without_moving_anyones_memory(env, monkeypatch):
    ana, ben, cy = env["c"]["ana"], env["c"]["ben"], env["c"]["cy"]
    _memoryx(monkeypatch)
    body = {**CONNECT, "team_id": str(env["team"].id)}
    for other in (ben, cy):  # a member, and someone outside the team
        r = await other.post(URL_CONNECT, json=body)
        assert r.status_code == 400 and "owner or admin" in r.json()["detail"]
    out = (await ana.post(URL_CONNECT, json=body)).json()
    assert out["team"] is True and out["default"] == "lumio"
    seen = (await ben.get("/api/memory-providers")).json()
    assert seen["default"] == "lumio" and [(o["id"], o["team_name"]) for o in seen["options"]] == [(out["connected"], env["team"].name)]
    # Ben may choose to keep his own memory there.
    assert (await ben.put("/api/memory-providers", json={"default": out["connected"]})).status_code == 200
    assert (await ana.get("/api/memory-providers")).json()["default"] == "lumio"
    # Her own link to the same project is a separate one.
    own = (await ana.post(URL_CONNECT, json=CONNECT)).json()
    assert own["connected"] != out["connected"] and own["default"] == own["connected"]


async def test_a_personal_key_cant_serve_a_team(env, monkeypatch):
    _memoryx(monkeypatch, kind="personal")
    r = await env["c"]["ana"].post(URL_CONNECT, json={**CONNECT, "team_id": str(env["team"].id)})
    assert r.status_code == 400 and "personal Memoryx key" in r.json()["detail"]
    assert (await env["c"]["ana"].get("/api/knowledge-bases")).json()["knowledge_bases"] == []
