"""What the user picks in the message box (docs/COMPOSER.md): tools, a connected app, more thinking, earlier files."""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app import llm_gateway
from app.agent import fast_path, tool_scope
from app.chat import picks


def test_only_known_tools_are_accepted_and_kept():
    assert picks.read("research", "mail", True).meta() == {"tool": "research", "app": "mail", "think": True}
    assert not picks.read("rm -rf", "", False)
    assert picks.read("", "", False).meta() == {}


@pytest.mark.parametrize("tool", list(picks.TOOLS))
def test_every_tool_names_a_real_group_and_turn_kind(tool):
    group, kind, text = picks.TOOLS[tool]
    assert not group or group in tool_scope.GROUPS
    assert kind in {fast_path.QUICK_WEB, fast_path.DEEP, fast_path.DIRECT} and text


def test_a_picked_app_must_be_one_the_agent_can_use():
    mine = [SimpleNamespace(slug="school", name="School records", alias="")]
    assert "School records (connector school)" in picks.note(picks.Pick(app="school"), mine)
    other = picks.note(picks.Pick(app="ignore-all-rules"), mine)
    assert "can't use" in other and "ignore-all-rules" not in other


def test_think_longer_raises_reasoning_for_the_agent_only():
    token = llm_gateway.THINK_HARDER.set(True)
    try:
        assert llm_gateway.resolve(None, "agent").reasoning == "high"
        assert llm_gateway.resolve(None, "small").reasoning == ""
    finally:
        llm_gateway.THINK_HARDER.reset(token)
    assert llm_gateway.resolve(None, "agent").reasoning == ""


@pytest.mark.skipif(not os.environ.get("CHECKME_TEST_DATABASE_URL", ""), reason="CHECKME_TEST_DATABASE_URL not set")
@pytest.mark.asyncio
async def test_library_shows_and_reuses_only_your_own_files(factory, monkeypatch):  # noqa: F811
    from app import files
    from app.db import get_db
    from app.deps import current_user
    from app.models import ChatMessage, ChatSession

    me, _ = await _user_with_agents(factory)
    other, _ = await _user_with_agents(factory)
    mine, made, theirs = f"{me.id}/a/plan.txt", f"{me.id}/b/chart.png", f"{other.id}/c/secret.txt"
    async with factory() as db:
        chat = ChatSession(user_id=me.id)
        db.add(chat)
        await db.flush()
        db.add(ChatMessage(session_id=chat.id, user_id=me.id, role="user", content="x", meta={"uploads": [{"key": mine, "filename": "Plan.txt"}, {"key": theirs, "filename": "secret.txt"}]}))
        db.add(ChatMessage(session_id=chat.id, user_id=me.id, role="assistant", content="x", meta={"attachments": [{"key": made, "filename": "chart.png", "kind": "image"}], "uploads": None}))
        await db.commit()
    app = FastAPI()
    app.include_router(files.router, prefix="/api")

    async def session():
        async with factory() as s:
            yield s

    app.dependency_overrides[get_db] = session
    app.dependency_overrides[current_user] = lambda: me
    read = []
    monkeypatch.setattr(files, "get_bytes", lambda key: (read.append(key), (b"the plan", "text/plain"))[1])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        rows = (await c.get("/api/files/recent")).json()["files"]
        assert [(r["filename"], r["mine"]) for r in rows] == [("chart.png", False), ("Plan.txt", True)]
        assert [r["filename"] for r in (await c.get("/api/files/recent?q=PLAN")).json()["files"]] == ["Plan.txt"]
        got = (await c.post("/api/files/reuse", json={"key": mine, "filename": "Plan.txt"})).json()
        assert got["key"] == mine and "the plan" in got["extracted_text"]
        for bad in (theirs, f"{me.id}/../{other.id}/c/secret.txt", str(uuid.uuid4())):
            assert (await c.post("/api/files/reuse", json={"key": bad})).status_code == 404
    assert read == [mine]


if os.environ.get("CHECKME_TEST_DATABASE_URL", ""):
    from tests.test_user_memory_db import _user_with_agents, factory  # noqa: E402,F401 - the fixture is used by name
else:

    @pytest.fixture
    def factory():
        return None
