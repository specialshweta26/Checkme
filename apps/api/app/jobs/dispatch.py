"""Postgres owns runs. Redis only shortens the wait after a successful commit."""
import asyncio
import logging

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.models import AgentJob, WorkflowRun

log = logging.getLogger(__name__)
CHANNEL = "checkme:jobs:ready"
pending = set()
workflow_ready = asyncio.Event()


class LostClaim(RuntimeError):
    pass


@event.listens_for(Session, "before_flush")
def guard(session, context, instances):
    for row in session.new | session.dirty:
        if isinstance(row, (AgentJob, WorkflowRun)) and row.status == "queued":
            session.info["notify_ready"] = True
    claim = session.info.get("job_claim")
    if claim:
        job_id, token = claim
        for row in session.dirty:
            if isinstance(row, AgentJob) and row.id == job_id:
                current = session.scalar(select(AgentJob.lease_token).where(
                    AgentJob.id == job_id, AgentJob.status == "running"
                ).with_for_update(key_share=True))
                if current != token:
                    raise LostClaim("worker no longer owns this job")
                if row.status != "running":
                    row.lease_token = None
                    session.info.pop("job_claim", None)


async def publish():
    from app.cache import get_redis
    try:
        await asyncio.wait_for(get_redis().publish(CHANNEL, "ready"), 1)
    except Exception:
        log.debug("Redis unavailable; workers will scan Postgres", exc_info=True)


@event.listens_for(Session, "after_commit")
def notify(session):
    if session.in_nested_transaction() or not session.info.pop("notify_ready", False):
        return
    from app.jobs.worker import wake
    wake()
    workflow_ready.set()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(publish())
    pending.add(task)
    task.add_done_callback(pending.discard)


async def listen():
    from app.cache import get_redis
    from app.jobs.worker import wake
    while True:
        try:
            async with get_redis().pubsub() as bus:
                await bus.subscribe(CHANNEL)
                async for item in bus.listen():
                    if item["type"] == "message":
                        wake()
                        workflow_ready.set()
        except Exception:
            log.debug("job listener reconnecting", exc_info=True)
        await asyncio.sleep(5)
