"""Process-local pool telemetry and conservative read transaction boundaries."""

import logging
import time
from contextvars import ContextVar

from sqlalchemy import event
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransactionOrigin
from sqlalchemy.pool import AsyncAdaptedQueuePool

log = logging.getLogger("assistant.pool")
wait = ContextVar("db_checkout", default=None)


class MeteredPool(AsyncAdaptedQueuePool):
    last_warning = 0.0

    def _do_get(self):
        start = time.monotonic()
        failed = False
        try:
            return super()._do_get()
        except PoolTimeout:
            failed = True
            raise
        finally:
            now = time.monotonic()
            ms = (now - start) * 1000
            stats = wait.get()
            if stats is not None:
                stats["db_wait_ms"] += ms
                stats["db_checkouts"] += 1
                stats["db_timeouts"] += int(failed)
            if (failed or ms >= 250 or self.checkedout() >= self.size()) and now - self.last_warning >= 10:
                self.last_warning = now
                log.warning("db checkout_ms=%.1f timeout=%s %s", ms, failed, self.status())


class TurnSession(Session):
    pass


@event.listens_for(TurnSession, "after_begin")
def track(session, transaction, connection):
    if transaction.parent is not None:
        session.info["read_only_tx"] = False
        return
    session.info["read_only_tx"] = transaction.origin == SessionTransactionOrigin.AUTOBEGIN

    @event.listens_for(connection, "before_execute")
    def check(conn, clause, multiparams, params, execution_options):
        # Exclude SQL text, DML, locks, flushing and explicit transactions.
        if not getattr(clause, "is_select", False) or getattr(clause, "_for_update_arg", None) is not None:
            session.info["read_only_tx"] = False


async def release_read(db):
    """Return an idle chat connection without expiring already loaded attributes."""
    from app.agent.serial_db import SerialSession

    if isinstance(db, SerialSession):
        async with db._lock:
            return await release_read(db.wrapped)
    if not isinstance(db, AsyncSession) or not isinstance(db.sync_session, TurnSession):
        return
    s = db.sync_session
    if (
        s.info.get("read_only_tx")
        and s.is_active
        and s.in_transaction()
        and not s.in_nested_transaction()
        and not s.expire_on_commit
        and not (s.dirty or s.new or s.deleted)
    ):
        await db.commit()
