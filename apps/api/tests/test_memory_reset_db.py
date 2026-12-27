"""The one-time memory reset (app/db.py): everything remembered goes, for every user, once; chats stay but are no longer
a source of memory. Needs a real Postgres."""

import os

import pytest
from sqlalchemy import func, select, text

from tests.test_memoryx_sync_db import _learn, _user_with_agents
from tests.test_standing_memory_db import _chat, factory  # noqa: F401

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


async def _reset(db):
    from app.db import _once, _reset_memory

    conn = await db.connection()
    if await _once(conn, "memory_reset_test"):
        await _reset_memory(conn)
    await db.commit()


@pytest.fixture(autouse=True)
async def fresh_marker(factory):  # noqa: F811
    async with factory() as db:
        await db.execute(text("CREATE TABLE IF NOT EXISTS app_migrations (name VARCHAR(120) PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT now())"))
        await db.execute(text("DELETE FROM app_migrations WHERE name = 'memory_reset_test'"))
        await db.commit()


async def test_everyones_memory_goes_once_and_chats_stay(factory):  # noqa: F811
    from app.agent import memory
    from app.models import (ChatMessage, MemoryBlock, MemoryChange, MemoryEntity, MemoryEntityAlias, MemoryEpisode, MemoryExtractJob,
                            MemoryPassage, MemorySeen)  # fmt: skip

    ann, (_c, home, dev) = await _user_with_agents(factory, "Home", "Dev")
    ben, (_b, ben_home) = await _user_with_agents(factory, "Home")
    async with factory() as db:
        await _learn(db, ann, home, "Prefers trains")
        await _learn(db, ann, dev, "Codename is Falcon", only_this_agent=True)
        await _learn(db, ben, ben_home, "Allergic to nuts")
        priya = MemoryEntity(user_id=ann.id, name="Priya", kind="person")
        db.add(priya)
        await db.flush()
        db.add_all([MemoryEntityAlias(user_id=ann.id, entity_id=priya.id, kind="name", value="priya"),
                    MemoryEpisode(user_id=ann.id, agent_id=home.id, observation="Booked a train"),
                    MemoryBlock(user_id=ann.id, agent_id=home.id, label="voice", value="Short sentences"),
                    MemoryExtractJob(user_id=ann.id, agent_id=home.id, request_id="r-reset", payload={"user_text": "old"}),
                    MemorySeen(user_id=ann.id, kind="mail_in", ref="m1")])  # fmt: skip
        await db.commit()
    async with factory() as db:
        await _chat(db, ann, dev, "The codename is Falcon", "Noted")
        assert await memory._search_history(db, ann.id, dev.id, "codename Falcon")
        await _reset(db)
    async with factory() as db:
        for model in (MemoryPassage, MemoryEntity, MemoryEntityAlias, MemoryEpisode, MemoryBlock, MemoryChange, MemoryExtractJob):
            assert await db.scalar(select(func.count()).select_from(model)) == 0, model.__tablename__
        assert await db.scalar(select(func.count()).select_from(MemorySeen).where(MemorySeen.user_id == ann.id)) == 1
        assert await db.scalar(select(func.count()).select_from(ChatMessage).where(ChatMessage.user_id == ann.id)) == 2
        # Neither the agent it was told to, nor another one now that the note protecting it is gone.
        for agent in (dev, home):
            assert await memory._search_history(db, ann.id, agent.id, "codename Falcon") == []
        # Fresh from here: new memories and chats count, and the reset never runs again.
        await _learn(db, ann, home, "Prefers buses")
        await _chat(db, ann, home, "The new codename is Heron", "Noted")
        await _reset(db)
        assert "Heron" in str(await memory._search_history(db, ann.id, home.id, "codename"))
        assert await db.scalar(select(func.count()).select_from(MemoryPassage)) == 1


async def test_only_copies_that_may_have_arrived_are_deleted_from_memoryx(factory):  # noqa: F811
    from app.models import KnowledgeBase, MemorySync

    user, _agents = await _user_with_agents(factory, "Home")
    async with factory() as db:
        kb = KnowledgeBase(user_id=user.id, name="M", base_url="https://memoryx.example", project_id="ws_1", key_enc="x")
        db.add(kb)
        await db.flush()
        rows = [("done", 1, 7, ""), ("pending", 3, None, "Memoryx didn't answer in time."), ("pending", 0, None, ""),
                ("pending", 9, None, "Couldn't check the Memoryx key: Memoryx refused the key."), ("skipped", 0, None, "")]  # fmt: skip
        db.add_all([MemorySync(user_id=user.id, knowledge_base_id=kb.id, target="t", kind="fact", source_id=n, part=0, op="save", status=status,
                               attempts=tries, remote_id=remote, error=why) for n, (status, tries, remote, why) in enumerate(rows)])  # fmt: skip
        await db.commit()
        await _reset(db)
        left = (await db.execute(select(MemorySync.source_id, MemorySync.op, MemorySync.status).order_by(MemorySync.source_id))).all()
    assert left == [(0, "delete", "pending"), (1, "delete", "pending")]
