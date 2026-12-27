"""After a memory reset (users.memory_reset_at), chats from before it are no longer a source of memory. Needs a real Postgres."""

import os

import pytest
from sqlalchemy import func, update

from tests.test_memoryx_sync_db import _user_with_agents
from tests.test_standing_memory_db import _chat, factory  # noqa: F401

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


async def test_chats_from_before_a_reset_are_not_searched(factory):  # noqa: F811
    from app.agent import memory
    from app.models import User

    ann, (_c, home, dev) = await _user_with_agents(factory, "Home", "Dev")
    ben, (_b, ben_home) = await _user_with_agents(factory, "Home")
    async with factory() as db:
        await _chat(db, ann, dev, "The codename is Falcon", "Noted")
        await _chat(db, ben, ben_home, "The codename is Osprey", "Noted")
        assert "Falcon" in str(await memory._search_history(db, ann.id, dev.id, "codename"))
        await db.execute(update(User).where(User.id == ann.id).values(memory_reset_at=func.now()))
        await db.commit()
        for agent in (dev, home):
            assert await memory._search_history(db, ann.id, agent.id, "codename") == []
        assert "Osprey" in str(await memory._search_history(db, ben.id, ben_home.id, "codename"))  # only for that user
        await _chat(db, ann, home, "The new codename is Heron", "Noted")
        assert "Heron" in str(await memory._search_history(db, ann.id, home.id, "codename"))
