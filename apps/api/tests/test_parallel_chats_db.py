"""Two chats of one user on the same connector never wait for each other's reply to finish."""

import asyncio
import os
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent.invoke import bump_usage
from app.models import Base, ToolUsage

URL = os.environ.get("CHECKME_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="needs CHECKME_TEST_DATABASE_URL")


@pytest.mark.asyncio
async def test_a_running_reply_does_not_hold_up_another_chats_connector_call():
    engine = create_async_engine(URL)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(lambda c: Base.metadata.tables["tool_usage"].create(c, checkfirst=True))
        make = async_sessionmaker(engine, expire_on_commit=False)
        user, conn_id = uuid.uuid4(), uuid.uuid4()
        async with make() as first, make() as second:
            await bump_usage(first, user, conn_id, "execute", True)  # this reply is still being written
            await asyncio.wait_for(bump_usage(second, user, conn_id, "execute", True), 3)
            await asyncio.wait_for(bump_usage(second, user, conn_id, "execute", False), 3)
        async with make() as db:
            row = (await db.execute(select(ToolUsage).where(ToolUsage.user_id == user))).scalar_one()
            assert (row.success, row.failure) == (2, 1)
    finally:
        await engine.dispose()
