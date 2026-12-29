"""The Chat page is its own window beside the agents: its chats, workflow runs and goals (docs/CHAT.md)."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


@pytest.fixture
async def factory():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.models import Base

    engine = create_async_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _user(db):
    from app.agents.service import ensure_coder_agent, ensure_default_agent
    from app.models import User

    uid = uuid.uuid4()
    user = User(id=uid, email=f"{uid.hex[:8]}@x.test", primary_provider="google")
    db.add(user)
    await db.flush()
    chief = await ensure_default_agent(db, user)
    coder = await ensure_coder_agent(db, user)
    await db.commit()
    return user, chief, coder


async def test_chat_and_each_agent_list_only_their_own_chats(factory):
    from app.agents import service
    from app.chat import routes
    from app.models import ChatSession

    now = datetime.now(timezone.utc)
    async with factory() as db:
        user, chief, coder = await _user(db)
        for i in range(routes.SESSIONS_PER_WINDOW + 5):  # a busy Chat page
            db.add(ChatSession(user_id=user.id, title=f"run {i}", agent_id=chief.id, channel="main", updated_at=now - timedelta(minutes=i)))
        db.add(ChatSession(user_id=user.id, title="with chief", agent_id=chief.id, updated_at=now - timedelta(days=9)))
        db.add(ChatSession(user_id=user.id, title="with coder", agent_id=coder.id, updated_at=now - timedelta(days=9)))
        await db.commit()
        rows = (await routes.sessions(user=user, db=db))["sessions"]
        assert len([r for r in rows if r["channel"] == "main"]) == routes.SESSIONS_PER_WINDOW
        assert {r["title"] for r in rows if r["channel"] == ""} == {"with chief", "with coder"}  # never pushed out

        team = await service.list_workspace(db, user)
        newest = next(r for r in rows if r["title"] == "run 0")
        assert team["chat_session_id"] == newest["id"]
        shown = next(a for a in team["agents"] if a["id"] == str(chief.id))
        assert shown["preview"] == "with chief"

        await service.clear_conversation(db, user, chief.id)  # clears Chief's window, not the Chat page
        left = (await db.execute(select(ChatSession.title).where(ChatSession.user_id == user.id))).scalars().all()
        assert "with chief" not in left and "run 0" in left


async def test_a_message_stays_in_the_window_it_was_sent_from(factory, monkeypatch):
    from fastapi import BackgroundTasks

    from app.chat import quick, routes
    from app.models import ChatSession

    monkeypatch.setattr(quick, "instant", lambda *a, **k: True)
    seen = []

    async def reply(db, user, sess, agent, text, progress_id, **k):
        seen.append((sess.id, sess.channel, agent.id))
        await db.commit()
        return {}

    monkeypatch.setattr(routes, "_instant_reply", reply)

    async def send(db, user, **body):
        await routes.chat(routes.ChatIn(message="hi", **body), BackgroundTasks(), None, user=user, db=db)
        return seen[-1]

    async with factory() as db:
        user, chief, coder = await _user(db)
        step = ChatSession(user_id=user.id, title="Workflow · Step", agent_id=coder.id, channel="main", state={"workflow": True})
        own = ChatSession(user_id=user.id, title="with chief", agent_id=chief.id)
        db.add_all([step, own])
        await db.commit()
        new = await send(db, user, channel="main")
        assert new[1:] == ("main", chief.id)
        assert (await send(db, user, channel="main", session_id=new[0]))[0] == new[0]
        # Going on in a workflow step's chat: the agent that ran the step answers.
        assert await send(db, user, channel="main", session_id=step.id) == (step.id, "main", coder.id)
        # An agent's own chat isn't the Chat page's, and the other way round.
        assert (await send(db, user, channel="main", session_id=own.id))[0] != own.id
        assert await send(db, user, agent_id=chief.id, session_id=own.id) == (own.id, "", chief.id)
        assert (await send(db, user, agent_id=chief.id, session_id=new[0]))[0] != new[0]


async def test_earlier_workflow_runs_and_goal_chats_move_to_the_chat_page(factory):
    from app.db import _migrate_chat_channel
    from app.models import ChatSession

    async with factory() as db:
        user, chief, _ = await _user(db)
        db.add_all([
            ChatSession(user_id=user.id, title="Workflow · A", agent_id=chief.id, state={"workflow": True}),
            ChatSession(user_id=user.id, title="Weight", agent_id=chief.id, state={"goal_id": "g1"}),
            ChatSession(user_id=user.id, title="I have a new goal: run 5k. Plan it", agent_id=chief.id),
            ChatSession(user_id=user.id, title="Sales today", agent_id=chief.id, state={}),
        ])  # fmt: skip
        await db.commit()

        async def where():
            rows = await db.execute(select(ChatSession.title, ChatSession.channel).where(ChatSession.user_id == user.id))
            return {t[:8]: c for t, c in rows.all()}

        conn = await db.connection()
        await _migrate_chat_channel(conn)
        assert await where() == {"Workflow": "main", "Weight": "main", "I have a": "", "Sales to": ""}  # the column was there
        await db.execute(text("ALTER TABLE chat_sessions DROP COLUMN channel"))
        await _migrate_chat_channel(conn)
        assert await where() == {"Workflow": "main", "Weight": "main", "I have a": "main", "Sales to": ""}
        await db.commit()
