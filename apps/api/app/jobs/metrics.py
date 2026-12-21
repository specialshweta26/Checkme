"""Run with python -m app.jobs.metrics. No customer data leaves the database."""
import asyncio
import json
from sqlalchemy import text

from app.db import SessionLocal


async def snapshot(factory=SessionLocal):
    async with factory() as db:
        rows = (await db.execute(text("""
            SELECT kind, coalesce(pool_hint, 'default') AS pool,
                   count(*) FILTER (WHERE status='queued' AND coalesce(available_at, now()) <= now()) AS ready,
                   count(*) FILTER (WHERE status='running') AS active,
                   count(*) FILTER (WHERE status='queued' AND available_at > now()) AS delayed,
                   extract(epoch FROM now() - min(created_at) FILTER
                       (WHERE status='queued' AND coalesce(available_at, now()) <= now()))::bigint AS oldest_seconds
            FROM agent_jobs WHERE status IN ('queued','running') GROUP BY 1,2
        """))).mappings()
        result = {"queues": [dict(r) for r in rows]}
        result["computer_leases"] = await db.scalar(text(
            "SELECT count(*) FROM job_computer_leases WHERE expires_at > now()"))
        result["workflows_ready"] = await db.scalar(text(
            "SELECT count(*) FROM workflow_runs WHERE status='queued'"))
        result["dead_letters_24h"] = await db.scalar(text("""
            SELECT count(*) FROM agent_jobs WHERE status='failed'
            AND finished_at > now() - interval '24 hours' AND meta ? 'dead_letter'
        """))
        return result


if __name__ == "__main__":
    print(json.dumps(asyncio.run(snapshot())))
