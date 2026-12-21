"""Starting up while other work holds the tables (app/db.py _GuardedConn). A deploy on 21 Dec 2026 failed because a change
that was already in place waited for a lock a running job held."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app import db as dbm

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")


class Conn:
    def __init__(self):
        self.ran = []

    async def execute(self, statement, *a, **k):
        self.ran.append(str(statement))


@pytest.mark.asyncio
async def test_only_statements_that_change_something_run():
    conn = Conn()
    g = dbm._GuardedConn(conn, {("t", "free"): True, ("t", "must"): False}, set())
    for sql in ("ALTER TABLE t ALTER COLUMN free DROP NOT NULL", "ALTER TABLE t ALTER COLUMN must SET NOT NULL",
                "ALTER TABLE IF EXISTS t DROP COLUMN IF EXISTS gone"):  # fmt: skip
        await g.execute(text(sql))
    assert conn.ran == [] and g.skipped == 3
    need = ["ALTER TABLE t ALTER COLUMN must DROP NOT NULL", "ALTER TABLE t ALTER COLUMN free SET NOT NULL",
            "ALTER TABLE t DROP COLUMN IF EXISTS free", "ALTER TABLE t ALTER COLUMN new SET NOT NULL"]  # fmt: skip
    for sql in need:
        await g.execute(text(sql))
    assert conn.ran == need


@pytest.mark.asyncio
@pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")
async def test_an_up_to_date_schema_starts_while_every_table_is_in_use(monkeypatch):
    engine = create_async_engine(URL)
    monkeypatch.setattr(dbm, "engine", engine)
    try:
        await dbm._migrate()
        async with engine.connect() as busy:
            for table in dbm.Base.metadata.tables:
                await busy.execute(text(f'LOCK TABLE "{table}" IN ROW EXCLUSIVE MODE'))
            await dbm._migrate()
            await busy.rollback()
    finally:
        await engine.dispose()
