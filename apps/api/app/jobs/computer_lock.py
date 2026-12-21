"""One job at a time on a user's computer, taken at the first computer call and kept until the job's turn ends.

Jobs that never touch the computer (mail, connectors, web research) run alongside it. Chat turns don't take this lock.
Worker turns also hold a renewable Postgres lease across replicas, acquired only on first computer use.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import uuid
import weakref
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.config import get_settings
from app.models import AgentJob, ComputerLease, ComputerTurn

log = logging.getLogger(__name__)

_LOCKS: "weakref.WeakValueDictionary[object, asyncio.Lock]" = weakref.WeakValueDictionary()


class JobComputer:
    """The current job's claim on its user's computer."""

    def __init__(self, user_id: object, on_wait: Callable[[], Awaitable[None]] | None = None, *, factory=None, claim=None):
        self.factory, self.claim, self.user_id = factory, claim, user_id
        self.token = uuid.uuid4()
        self.renewal = None
        self.owner = asyncio.current_task() if factory else None
        self.started = self.remaining = None
        lock = _LOCKS.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            _LOCKS[user_id] = lock
        self._lock = lock  # keeps the shared lock alive while this job exists
        self._gate = asyncio.Lock()  # parallel tool calls in one job must take the lock only once
        self._on_wait = on_wait
        self.held = False

    async def ensure(self) -> None:
        if self.held:
            return
        async with self._gate:
            if self.held:
                return
            if self._lock.locked() and self._on_wait is not None:
                try:
                    await self._on_wait()
                except Exception:  # noqa: BLE001 - a missed status line must not stop the job
                    log.debug("could not report the wait for the computer", exc_info=True)
            await self._lock.acquire()
            try:
                if self.factory:
                    while not await self.acquire_db():
                        await asyncio.sleep(1)
                    self.started = asyncio.get_running_loop().time()
                    self.renewal = asyncio.create_task(self.renew())
                self.held = True
            except BaseException:
                self._lock.release()
                raise

    async def acquire_db(self):
        from app.connectors import server_box
        async with self.factory() as db:
            cap = get_settings().job_computer_limit
            if cap > 0:
                await db.execute(select(func.pg_advisory_xact_lock(73105062)))
                occupied = await db.scalar(select(func.count()).select_from(ComputerLease).where(
                    ComputerLease.expires_at > func.now()))
                if occupied >= cap:
                    return False
            values = dict(token=self.token, expires_at=func.now() + timedelta(seconds=60))
            row = await db.scalar(insert(ComputerLease).values(user_id=self.user_id, **values)
                .on_conflict_do_update(index_elements=[ComputerLease.user_id], set_=values,
                                       where=ComputerLease.expires_at <= func.now()).returning(ComputerLease.token))
            if not row:
                return False
            settings = get_settings()
            budget = settings.daily_computer_seconds
            if settings.pro_daily_computer_seconds:
                from app.billing import service as billing
                if billing.enabled() and await billing.is_pro(db, self.user_id):
                    budget = settings.pro_daily_computer_seconds
            if budget > 0:
                midnight = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
                used = await db.scalar(select(func.sum(ComputerTurn.seconds)).where(
                    ComputerTurn.user_id == self.user_id, ComputerTurn.started_at >= midnight))
                self.remaining = budget - (used or 0)
                if self.remaining <= 0:
                    from connector_core import ToolError
                    raise ToolError("Daily computer time is used up. Try a connector or wait until midnight UTC.")
            provider = "server" if server_box.active() else (settings.computer_backend or "computer")
            db.add(ComputerTurn(user_id=self.user_id, token=self.token, provider=provider,
                                job_id=self.claim[0] if self.claim else None))
            if self.claim:
                job_id, lease = self.claim
                result = await db.execute(update(AgentJob).where(
                    AgentJob.id == job_id, AgentJob.lease_token == lease, AgentJob.status == "running"
                ).values(computer_started_at=func.now(), execution_provider=provider, pool_hint="computer"))
                if not result.rowcount:
                    raise asyncio.CancelledError()
            await db.commit()
            return True

    def owned(self):
        return (ComputerLease.user_id == self.user_id, ComputerLease.token == self.token)

    async def record_seconds(self, db):
        elapsed = asyncio.get_running_loop().time() - self.started
        await db.execute(update(ComputerTurn).where(
            ComputerTurn.user_id == self.user_id, ComputerTurn.token == self.token
        ).values(seconds=elapsed))
        return elapsed

    async def renew(self):
        try:
            while True:
                await asyncio.sleep(15)
                async with self.factory() as db:
                    result = await db.execute(update(ComputerLease).where(*self.owned(), ComputerLease.expires_at > func.now())
                                              .values(expires_at=func.now() + timedelta(seconds=60)))
                    seconds = await self.record_seconds(db)
                    await db.commit()
                    if self.remaining is not None and seconds >= self.remaining:
                        from app.agent import cancel
                        run = cancel.current.get()
                        if run:
                            run.cancel("limit:time_limit:Daily computer time reached. Continue tomorrow?")
                            return
                        self.owner.cancel()
                        return
                    if not result.rowcount:
                        break
        except Exception:
            log.exception("computer lease renewal failed")
        self.owner.cancel()

    async def close(self):
        try:
            if self.renewal:
                self.renewal.cancel()
                await asyncio.gather(self.renewal, return_exceptions=True)
                from app.agent.meter import count
                count("computer_seconds", asyncio.get_running_loop().time() - self.started,
                      user_id=self.user_id, feature="jobs")
                async with self.factory() as db:
                    await self.record_seconds(db)
                    await db.execute(delete(ComputerLease).where(*self.owned()))
                    await db.commit()
        except Exception:
            log.exception("computer lease cleanup failed; lease will expire")
        finally:
            self.release()

    def release(self) -> None:
        if self.held:
            self.held = False
            self._lock.release()


current: contextvars.ContextVar[JobComputer | None] = contextvars.ContextVar("job_computer", default=None)


async def ensure() -> None:
    """Wait for the computer if this call runs inside a job. Outside a job this does nothing."""
    claim = current.get()
    if claim is not None:
        await claim.ensure()
