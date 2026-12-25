import asyncio
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db_pressure import TurnSession, release_read, wait, MeteredPool
from app.inbox import routes
from app.connectors.mcp_policy import public_timing


@pytest.mark.asyncio
async def test_release_only_clean_implicit_reads():
    engine = create_engine("sqlite://")
    db = AsyncSession(expire_on_commit=False, sync_session_class=TurnSession)
    s = db.sync_session
    s.bind = engine
    s.execute(select(1))
    await release_read(db)
    assert not s.in_transaction()
    with s.begin():
        s.execute(select(2))
        await release_read(db)
        assert s.in_transaction()
    s.execute(text("create table test (id integer)"))
    s.execute(text("insert into test values (42)"))
    s.execute(select(3))
    await release_read(db)
    assert s.in_transaction()
    s.rollback()
    assert s.scalar(text("select count(*) from test")) == 0
    await db.close()
    engine.dispose()


@pytest.mark.asyncio
async def test_coalesce_same_user_without_cross_user_sharing(monkeypatch):
    poll = AsyncMock(side_effect=lambda key: key)
    monkeypatch.setattr(routes, "_poll", poll)
    assert await asyncio.gather(*(routes._shared_badge(k) for k in [1, 1, 2])) == [1, 1, 2]
    assert poll.await_count == 2
    assert not routes._polls


@pytest.mark.asyncio
async def test_skip_stream_tick_under_pressure(monkeypatch):
    monkeypatch.setattr(routes.engine.pool, "checkedout", lambda: 100)
    assert await routes._poll(1) is False


def test_checkout_and_public_timings():
    pool = MeteredPool(lambda: None)
    stats = dict(db_wait_ms=0, db_checkouts=0, db_timeouts=0)
    token = wait.set(stats)
    try:
        with pytest.raises(RuntimeError):
            pool._creator = lambda: (_ for _ in ()).throw(RuntimeError())
            pool._do_get()
    finally:
        wait.reset(token)
    assert stats["db_checkouts"] == 1
    info = public_timing({"timing": {**stats, "llm_ms": 75, "reply_ms": 110}})
    assert info["performance"]["model_ms"] == 75
    assert info["performance"]["db_wait_ms"] >= 0
