from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import select

from app.db import SessionLocal
from app.jobs import service
from app.models import AgentJob, ChatSession, ScheduledTask, User, working
from app.tasks.service import advance, agent_for_task

log = logging.getLogger(__name__)
INTERVAL_SEC = 3
BATCH = 50


async def scheduler_loop() -> None:
    await asyncio.sleep(4)
    while True:
        try:
            if await tick() == BATCH:
                await asyncio.sleep(0)
                continue
        except Exception:  # noqa: BLE001
            log.exception("scheduler tick failed")
        await asyncio.sleep(INTERVAL_SEC)


async def tick() -> int:
    now = datetime.now(timezone.utc)
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(ScheduledTask)
                .where(ScheduledTask.status == "active", ScheduledTask.next_run_at <= now, working(ScheduledTask.user_id))
                .order_by(ScheduledTask.next_run_at)
                .limit(BATCH)
                # The API may run more than one replica. Lock due rows while we
                # reserve them so only one scheduler instance can claim each run.
                .with_for_update(skip_locked=True)
            )
        ).scalars().all()
        for task in rows:
            user = await db.get(User, task.user_id)
            if user is None:
                task.status = "paused"
                continue
            # Coalesce overdue recurring ticks while one is still queued/running.
            busy = await db.scalar(select(AgentJob.id).where(
                AgentJob.scheduled_task_id == task.id,
                AgentJob.status.in_(("queued", "running")),
            ).limit(1))
            if busy is None:
                agent = await agent_for_task(db, user, task)
                sess = await db.get(ChatSession, task.chat_session_id) if task.chat_session_id else None
                if not sess or sess.user_id != user.id or sess.agent_id != agent.id:
                    sess = ChatSession(user_id=user.id, agent_id=agent.id, title=f"Task · {task.title}"[:200],
                                       state={"scheduled_task_id": str(task.id)})
                    db.add(sess)
                    await db.flush()
                    task.chat_session_id = sess.id
                job = service.new_job(user.id, agent=agent, kind="scheduled", role="worker", scheduled_task_id=task.id,
                                      title=f"Scheduled · {task.title}", session_id=sess.id,
                                      prompt="This is a scheduled run. Complete the work now. Do not schedule another task.\n"
                                      + (task.instruction or task.prompt or task.title or ""))
                job.dispatch_key = f"schedule:{task.id}:{task.next_run_at.isoformat()}"
                job.pool_hint = await db.scalar(select(AgentJob.pool_hint).where(
                    AgentJob.scheduled_task_id == task.id, AgentJob.status == "done"
                ).order_by(AgentJob.created_at.desc()).limit(1))
                db.add(job)
                db.add(service.event(job, "status", "Scheduled run queued", {"status": "queued"}))
            advance(task, user.timezone or "Asia/Kolkata")
        await db.commit()
        return len(rows)


async def start_scheduler() -> asyncio.Task:
    return asyncio.create_task(scheduler_loop(), name="task-scheduler")
