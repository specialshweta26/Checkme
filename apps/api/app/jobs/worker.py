"""In-process job worker, started next to the task scheduler in the API lifespan.

- Polls every POLL_S for queued jobs and claims them with FOR UPDATE SKIP LOCKED.
- Up to MAX_PER_USER running jobs per user, at most MAX_CONCURRENT overall. Jobs that use the computer take turns on
  it (see computer_lock), so a long coding job doesn't delay a job that only needs connectors.
- A heartbeat is written every HEARTBEAT_S while a job runs; jobs whose heartbeat is older than
  STALE_S (the process died or was redeployed) are requeued, and failed after MAX_ATTEMPTS.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable

from sqlalchemy import and_, func, or_, select, update

from app.config import get_settings
from app.jobs.dispatch import LostClaim
from app.jobs.handover import superseded
from app.jobs import computer_lock, service
from app.jobs.runner import run_job
from app.models import AgentJob

log = logging.getLogger(__name__)

POLL_S = 3
LOGIN_POLL_TICKS = 5  # jobs waiting on a CLI sign-in are checked about every 15 s
HEARTBEAT_S = 20
STALE_S = 90
MAX_CONCURRENT = max(1, get_settings().job_concurrency)
MAX_PER_USER = 3  # leaves a slot for other users, since all jobs share MAX_CONCURRENT
MAX_ATTEMPTS = 3

_wake = asyncio.Event()


def wake() -> None:
    """Nudge the worker after queueing a job so it starts without waiting a full poll."""
    try:
        _wake.set()
    except RuntimeError:
        pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def recover_stale(session_factory: Callable) -> int:
    cutoff = _now() - timedelta(seconds=STALE_S)
    moved = 0
    async with session_factory() as db:
        rows = (
            await db.execute(
                select(AgentJob)
                .where(
                    AgentJob.status == "running",
                    or_(
                        AgentJob.heartbeat_at < cutoff,
                        and_(AgentJob.heartbeat_at.is_(None), AgentJob.started_at < cutoff),
                    ),
                )
                .with_for_update(skip_locked=True)
                .limit(20)
            )
        ).scalars().all()
        for job in rows:
            moved += 1
            job.lease_token = None
            job.available_at = _now() + timedelta(seconds=min(300, 2 ** (job.attempts or 0)))
            if (job.attempts or 0) >= MAX_ATTEMPTS:
                job.meta = {**(job.meta or {}), "dead_letter": "interrupted", "failed_at": _now().isoformat()}
                from app.agent import outcome

                steps = (await db.execute(
                    select(service.JobEvent.text).where(service.JobEvent.job_id == job.id, service.JobEvent.kind == "step")
                    .order_by(service.JobEvent.id.desc()).limit(8)
                )).scalars().all()  # fmt: skip
                report = outcome.stalled(
                    [{"text": t} for t in reversed(steps)],
                    why=f"The run was interrupted {job.attempts} times (the server restarted or the run hung), so it was stopped.",
                )
                for ev in service.incomplete(job, report):
                    db.add(ev)
                await service.after_terminal(db, job)
            else:
                job.status = "queued"
                job.meta = {**(job.meta or {}), "restarted": True}
                db.add(service.event(job, "status", "Restarting after an interruption", {"status": "queued"}))
        await db.commit()
    return moved


async def deliver_answers(session_factory: Callable) -> int:
    """Answers the user gave to a delegated worker's question (jobs.service.deliver_answers). Never raises."""
    try:
        async with session_factory() as db:
            moved = await service.deliver_answers(db)
            await db.commit()
        return len(moved)
    except Exception:  # noqa: BLE001 - the next tick tries again
        log.exception("delivering worker answers failed")
        return 0


def pick_jobs(queued: Iterable, running_users: Iterable, limit: int) -> list:
    """The queued jobs to start, oldest first, without passing MAX_PER_USER for any user."""
    counts = Counter(running_users)
    picked = []
    for job in queued:
        if len(picked) >= limit:
            break
        if counts[job.user_id] >= MAX_PER_USER:
            continue
        counts[job.user_id] += 1
        picked.append(job)
    return picked


async def claim(session_factory: Callable, limit: int, *, tokens=False) -> list:
    """Lock candidate rows, then serialize admission for each tenant across replicas."""
    if limit <= 0:
        return []
    pool = get_settings().job_pool
    automation = AgentJob.kind.in_(("scheduled", "event"))
    filters = {
        "all": [], "automation": [automation], "interactive": [~automation],
        "computer": [automation, AgentJob.pool_hint == "computer"],
        "connector": [automation, AgentJob.pool_hint.is_distinct_from("computer")],
    }[pool]
    async with session_factory() as db:
        full = select(AgentJob.user_id).where(AgentJob.status == "running").group_by(
            AgentJob.user_id).having(func.count() >= MAX_PER_USER)
        rows = (await db.scalars(select(AgentJob).where(
            AgentJob.status == "queued", AgentJob.user_id.not_in(full), *filters,
            or_(AgentJob.available_at.is_(None), AgentJob.available_at <= func.now()),
        ).order_by(AgentJob.created_at, AgentJob.id).limit(limit * 4).with_for_update(skip_locked=True))).all()
        picked = []
        for job in rows:
            if len(picked) >= limit:
                break
            if not await db.scalar(select(func.pg_try_advisory_xact_lock(
                func.hashtextextended("job:" + str(job.user_id), 0)))):
                continue
            count = await db.scalar(select(func.count()).select_from(AgentJob).where(
                AgentJob.user_id == job.user_id, AgentJob.status == "running"))
            if count >= MAX_PER_USER:
                continue
            job.status = "running"
            job.lease_token = uuid.uuid4()
            job.available_at = job.computer_started_at = None
            job.execution_provider = "api"
            job.attempts = (job.attempts or 0) + 1
            job.started_at = job.started_at or _now()
            job.heartbeat_at = _now()
            picked.append((job.id, job.user_id, job.lease_token) if tokens else (job.id, job.user_id))
        await db.commit()
    return picked


async def _heartbeat(session_factory, job_id, lease, owner):
    last = asyncio.get_running_loop().time()
    while True:
        await asyncio.sleep(HEARTBEAT_S)
        try:
            async with session_factory() as db:
                result = await db.execute(update(AgentJob).where(
                    AgentJob.id == job_id, AgentJob.status == "running", AgentJob.lease_token == lease,
                ).values(heartbeat_at=_now()))
                await db.commit()
                if not result.rowcount:
                    current = await db.get(AgentJob, job_id)
                    if current is not None and current.status in ("running", "queued"):
                        owner.cancel()
                    return
                last = asyncio.get_running_loop().time()
        except Exception:
            log.warning("heartbeat failed for %s", job_id, exc_info=True)
            if asyncio.get_running_loop().time() - last >= STALE_S - HEARTBEAT_S:
                owner.cancel()
                return


CANCEL_WATCH_S = 3


async def _watch_cancel(session_factory: Callable, job_id, run, lease=None) -> None:
    """Cooperative stop for jobs cancelled from another process (or a DB-only cancel): poll the status."""
    while not run.cancelled:
        await asyncio.sleep(CANCEL_WATCH_S)
        try:
            async with session_factory() as db:
                job = await db.get(AgentJob, job_id)
                status = getattr(job, "status", None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.debug("cancel watch failed: %s", exc)
            continue
        if lease and status in ("running", "queued") and job.lease_token != lease:
            run.task.cancel()
            return
        if status == "cancelled":
            run.cancel("cancelled")
            return
        if status is None or status in service.TERMINAL:
            return


async def _watch_limits(session_factory: Callable, job_id, run, every: float | None = None) -> None:
    """The agent's limits while a task runs (docs/BUDGETS.md): past its time limit or its budget, stop this run so the
    runner pauses the task with a question."""
    from app.budgets import service as budgets
    from app.models import WorkspaceAgent

    started = asyncio.get_running_loop().time()
    every = every or budgets.WATCH_S
    while not run.cancelled:
        await asyncio.sleep(every)
        try:
            async with session_factory() as db:
                job = await db.get(AgentJob, job_id)
                if job is None or job.status != "running":
                    return
                cap = get_settings().job_computer_seconds
                if cap > 0 and job.computer_started_at and (_now() - job.computer_started_at).total_seconds() >= cap:
                    run.cancel(f"limit:{budgets.TIME_LIMIT}:Computer time limit reached. Continue?")
                    return
                agent = await db.get(WorkspaceAgent, job.agent_id) if job.agent_id else None
                lim = budgets.limits(agent) if agent is not None else {}
                if not lim:
                    continue
                minutes = (asyncio.get_running_loop().time() - started) / 60
                if lim.get("task_minutes") and minutes >= lim["task_minutes"]:
                    text = f"{agent.name} has worked on this for {lim['task_minutes']} minutes, the limit you set. Keep going, or stop it here?"
                    run.cancel(f"limit:{budgets.TIME_LIMIT}:{text}")
                    return
                if not budgets.may_overspend(job):
                    st = await budgets.status(db, agent)
                    if st["over"]:
                        run.cancel(f"limit:{budgets.BUDGET}:{budgets.over_text(agent, st)} Run this task anyway today, or leave it for now?")
                        return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.debug("limits watch failed: %s", exc)


async def _run_one(session_factory: Callable, job_id, user_id=None, lease=None) -> None:
    from app.agent import cancel as run_cancel

    async def report_wait() -> None:
        async with session_factory() as db:
            job = await db.get(AgentJob, job_id)
            if job is not None:
                db.add(service.event(job, "status", "Waiting for the computer; another job is using it"))
                await db.commit()

    beat = asyncio.create_task(_heartbeat(session_factory, job_id, lease, asyncio.current_task()))
    run = run_cancel.register(run_cancel.job_key(job_id), user_id=user_id, kind="job", job_id=job_id)
    computer = computer_lock.JobComputer(user_id, report_wait, factory=session_factory if lease else None, claim=(job_id, lease))
    token = run_cancel.current.set(run)
    computer_token = computer_lock.current.set(computer)
    from app.agent.meter import METER

    meter_token = METER.set((user_id, "jobs")) if user_id else None
    try:
        inner = asyncio.create_task(run_job(job_id, session_factory, **({"lease": lease} if lease else {})), name=f"job-run-{job_id}")
    finally:
        computer_lock.current.reset(computer_token)
        if meter_token is not None:
            METER.reset(meter_token)
        run_cancel.current.reset(token)
    run.task = inner
    watch = asyncio.create_task(_watch_cancel(session_factory, job_id, run, lease))
    limits_watch = asyncio.create_task(_watch_limits(session_factory, job_id, run))
    try:
        try:
            status = await inner
        except asyncio.CancelledError:
            inner.cancel()  # the worker itself is stopping
            raise
        log.info("job %s -> %s", job_id, status)
    except asyncio.CancelledError:
        raise
    except LostClaim:
        log.warning("discarded obsolete attempt for %s", job_id)
    except Exception:  # noqa: BLE001
        log.exception("job %s crashed", job_id)
        try:
            async with session_factory() as db:
                job = await db.get(AgentJob, job_id, with_for_update=True)
                if job is not None and job.status == "running" and job.lease_token == lease:
                    db.add(service.fail(job, "The job crashed."))
                    await service.after_terminal(db, job)
                    await db.commit()
        except Exception:  # noqa: BLE001
            log.exception("could not mark job %s failed", job_id)
    finally:
        beat.cancel()
        await computer.close()
        watch.cancel()
        limits_watch.cancel()
        run_cancel.unregister(run.key, run)
        wake()  # a parent may have been requeued


async def worker_loop(session_factory: Callable | None = None) -> None:
    if session_factory is None:
        from app.db import SessionLocal

        session_factory = SessionLocal
    await asyncio.sleep(5)
    active: dict = {}  # task -> user_id
    maintenance = recovery = logins = 0.0
    login_poll: asyncio.Task | None = None
    try:
        while True:
            _wake.clear()
            try:
                now = asyncio.get_running_loop().time()
                if now >= recovery:
                    recovery = now + 15
                    await recover_stale(session_factory)
                await deliver_answers(session_factory)
                if now >= maintenance:
                    maintenance = now + 3600
                    from app.agent.run_store import prune_old
                    await prune_old(session_factory)
                if now >= logins and (login_poll is None or login_poll.done()):
                    logins = now + LOGIN_POLL_TICKS * POLL_S
                    login_poll = asyncio.create_task(_poll_logins(session_factory), name="login-poll")
                for task in [t for t in active if t.done()]:
                    active.pop(task, None)
                picked = [] if await superseded("jobs") else await claim(session_factory, MAX_CONCURRENT - len(active), tokens=True)
                for job_id, user_id, lease in picked:
                    task = asyncio.create_task(_run_one(session_factory, job_id, user_id, lease), name=f"job-{job_id}")
                    active[task] = user_id
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("job worker tick failed")
            try:
                await asyncio.wait_for(_wake.wait(), timeout=POLL_S)
            except asyncio.TimeoutError:
                pass
    finally:
        children = list(active)
        if login_poll:
            children.append(login_poll)
        for child in children:
            child.cancel()
        await asyncio.gather(*children, return_exceptions=True)


async def _poll_logins(session_factory: Callable) -> None:
    """Resume jobs whose user finished a CLI browser / device sign-in (see app.agent.cli_login)."""
    from app.agent import cli_login

    try:
        if await cli_login.poll_waiting_logins(session_factory):
            wake()
    except Exception:  # noqa: BLE001
        log.exception("login poll failed")


async def start_job_worker() -> asyncio.Task:
    return asyncio.create_task(worker_loop(), name="job-worker")
