"""Daily clean-up of internal logs nobody sees: how a message was routed, and which channel message ids were already
handled. Never chats, jobs, runs, memory or anything else a user can open."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

log = logging.getLogger(__name__)
KEEP_DAYS = 30
BATCH = 5000
EVERY_S = 24 * 3600
TABLES = (("route_logs", "id"), ("channel_inbound", "message_id"))


async def tidy(session_factory, now: datetime | None = None) -> dict[str, int]:
    """Delete old rows in small batches, so no table is locked for long. Two processes at once are harmless."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=KEEP_DAYS)
    gone: dict[str, int] = {}
    for table, key in TABLES:
        gone[table] = 0
        while True:
            async with session_factory() as db:
                res = await db.execute(text(
                    f"DELETE FROM {table} WHERE {key} IN (SELECT {key} FROM {table} WHERE created_at < :c LIMIT :n FOR UPDATE SKIP LOCKED)"
                ), {"c": cutoff, "n": BATCH})  # fmt: skip
                await db.commit()
            gone[table] += res.rowcount or 0
            if (res.rowcount or 0) < BATCH:
                break
            await asyncio.sleep(0.2)
    return gone


async def loop() -> None:
    from app.db import SessionLocal

    await asyncio.sleep(600)  # not while a deploy is starting up
    while True:
        try:
            log.info("internal logs tidied: %s", await tidy(SessionLocal))
            from app.privacy import service as privacy

            log.info("old security log entries deleted: %s", await privacy.tidy(SessionLocal))
        except Exception:  # noqa: BLE001
            log.exception("tidying internal logs failed")
        await asyncio.sleep(EVERY_S)
