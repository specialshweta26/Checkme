"""End-to-end job flow against a real Postgres (claim with SKIP LOCKED, approvals, chat post-back).

Skipped unless CHECKME_TEST_DATABASE_URL is set, e.g.
  CHECKME_TEST_DATABASE_URL=postgresql+asyncpg://assistant:assistant@localhost:5432/assistant_test uv run pytest -q tests/test_jobs_db.py
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import select, text

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


@pytest.fixture
async def factory():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.db import _migrate_jobs
    from app.models import Base

    engine = create_async_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
        await _migrate_jobs(conn)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _user_and_agent(factory, name="Coder"):
    from app.models import User, WorkspaceAgent

    async with factory() as db:
        user = User(email=f"{uuid.uuid4().hex[:8]}@x.test", primary_provider="google")
        db.add(user)
        await db.flush()
        agent = WorkspaceAgent(user_id=user.id, name=name, focus="coding", kind="custom")
        db.add(agent)
        await db.commit()
        return user, agent


async def test_job_runs_waits_for_approval_and_posts_to_chat(factory):
    from app.agent.confirm import sign_confirm
    from app.jobs import service, worker
    from app.jobs.runner import run_job
    from app.models import AgentJob, ChatMessage, JobEvent, WorkspaceAgent

    user, agent = await _user_and_agent(factory)
    async with factory() as db:
        job = await service.create_job(db, user, agent=agent, prompt="Fix a/b", role="coder")
        await db.commit()
        job_id = job.id

    picked = await worker.claim(factory, 4)
    assert [p[0] for p in picked if p[1] == user.id] == [job_id]
    calls = []
    token = sign_confirm("tool", {"slug": "coding", "tool": "push_branch", "args": {"repo": "a/b", "branch": "agent/x"}}, ttl=3600)

    async def agent_impl(db, user_, session_id, request_id, history, query, confirmations, **kw):
        calls.append({"query": query, "history": list(history), "confirmations": confirmations, "auto_confirm": kw["auto_confirm"], "job": kw["job"]})
        await kw["progress"].emit("Cloning a/b", kind="tool", tool="git_checkout")
        if not confirmations:
            return {"text": "Pushed? Waiting for approval.", "pending_confirms": [{"token": token, "title": "Push agent/x"}]}
        await kw["progress"].record("pr", "Pull request: https://github.com/a/b/pull/1", {"url": "https://github.com/a/b/pull/1"})
        return {"text": "Opened https://github.com/a/b/pull/1"}

    assert await run_job(job_id, factory, agent_impl) == "waiting_approval"
    assert calls[0]["auto_confirm"] is False and "[Background job" in calls[0]["query"]

    async with factory() as db:
        job = await db.get(AgentJob, job_id)
        assert job.session_id is not None  # a session was created for it
        events = (await service.tree(db, user, job.root_id))["events"]
        assert [e["kind"] for e in events] == ["status", "status", "step", "message", "approval"]
        assert (await db.get(WorkspaceAgent, agent.id)).unread is True
        for ev in service.approve(job, token):
            db.add(ev)
        await db.commit()

    assert await worker.claim(factory, 4)
    assert await run_job(job_id, factory, agent_impl) == "done"
    assert calls[1]["confirmations"][0]["tool"] == "push_branch"
    assert "approved" in calls[1]["query"]
    assert len(calls[1]["history"]) == 2 and calls[0]["history"] == []  # first turn kept

    async with factory() as db:
        job = await db.get(AgentJob, job_id)
        assert job.status == "done" and "pull/1" in job.result
        msgs = (await db.execute(select(ChatMessage).where(ChatMessage.session_id == job.session_id))).scalars().all()
        assert msgs[-1].meta["job"]["status"] == "done" and "pull/1" in msgs[-1].content
        kinds = [e.kind for e in (await db.execute(select(JobEvent).where(JobEvent.job_id == job_id).order_by(JobEvent.id))).scalars()]
        assert "pr" in kinds and kinds[-1] == "result"


async def test_per_user_limit_and_stale_recovery(factory, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from app.jobs import service, worker
    from app.models import AgentJob

    user, agent = await _user_and_agent(factory)
    other, other_agent = await _user_and_agent(factory)
    async with factory() as db:
        a = await service.create_job(db, user, agent=agent, prompt="one")
        b = await service.create_job(db, user, agent=agent, prompt="two")
        c = await service.create_job(db, other, agent=other_agent, prompt="three")
        await db.commit()
    monkeypatch.setattr(worker, "MAX_PER_USER", 1)
    picked = {p[0] for p in await worker.claim(factory, 4)}
    assert a.id in picked and c.id in picked and b.id not in picked
    assert b.id not in {p[0] for p in await worker.claim(factory, 4)}  # user is at the limit

    async with factory() as db:
        row = await db.get(AgentJob, a.id)
        row.heartbeat_at = datetime.now(timezone.utc) - timedelta(seconds=worker.STALE_S + 30)
        await db.commit()
    assert await worker.recover_stale(factory) >= 1
    async with factory() as db:
        assert (await db.get(AgentJob, a.id)).status == "queued"
        for jid in (a.id, b.id, c.id):
            for ev in service.cancel(await db.get(AgentJob, jid)):
                db.add(ev)
        await db.commit()


async def test_failure_marks_failed_and_tells_chat(factory):
    from app.jobs import service, worker
    from app.jobs.runner import run_job
    from app.models import AgentJob

    user, agent = await _user_and_agent(factory)
    async with factory() as db:
        job = await service.create_job(db, user, agent=agent, prompt="explode")
        await db.commit()
    await worker.claim(factory, 4)

    async def boom(*a, **kw):
        raise RuntimeError("sandbox unavailable")

    assert await run_job(job.id, factory, boom) == "failed"
    async with factory() as db:
        row = await db.get(AgentJob, job.id)
        assert "sandbox unavailable" in row.error


async def test_webhook_delivery_queues_one_agent_job_and_deduplicates(factory):
    from app.automations.service import accept_webhook, create_webhook
    from app.models import AgentJob

    user, agent = await _user_and_agent(factory, "Inbox Manager")
    async with factory() as db:
        hook = await create_webhook(
            db,
            user,
            name="New issue triage",
            trigger="issues",
            condition="Only process newly opened issues.",
            action="Summarize the issue and prepare a priority recommendation.",
            agent_id=agent.id,
            requires_approval=True,
        )
        created = await accept_webhook(
            db,
            hook["id"],
            secret=hook["secret"],
            event_name="issues",
            event_id="delivery-1",
            payload={"action": "opened", "issue": {"number": 42, "title": "Fix login"}},
        )
        assert created["accepted"] and not created["duplicate"]
        job_id = uuid.UUID(created["job_id"])
        job = await db.get(AgentJob, job_id)
        assert job is not None and job.kind == "event" and job.status == "queued"
        assert job.meta["requires_approval"] is True
        assert "Fix login" in job.prompt

    async with factory() as db:
        duplicate = await accept_webhook(
            db,
            hook["id"],
            secret=hook["secret"],
            event_name="issues",
            event_id="delivery-1",
            payload={"action": "opened", "issue": {"number": 42, "title": "Fix login"}},
        )
        assert duplicate["duplicate"] is True and duplicate["job_id"] == str(job_id)
        mismatch = await accept_webhook(
            db,
            hook["id"],
            secret=hook["secret"],
            event_name="push",
            event_id="delivery-2",
            payload={"ref": "main"},
        )
        assert mismatch["ignored"] is True


async def _drain(factory, agent_impl, user_id, limit=20):
    """Run queued jobs for one user until nothing is claimable."""
    from app.jobs import worker
    from app.jobs.runner import run_job

    seen = []
    for _ in range(limit):
        picked = [p for p in await worker.claim(factory, 4) if p[1] == user_id]
        if not picked:
            break
        for job_id, _ in picked:
            seen.append((job_id, await run_job(job_id, factory, agent_impl)))
    return seen


async def test_planner_coder_reviewer_then_user_approves_merge(factory):
    from app.agent.deep import RunContext, delegate_job
    from app.jobs import service
    from app.models import AgentJob, ChatMessage, ChatSession

    user, agent = await _user_and_agent(factory)
    async with factory() as db:
        sess = ChatSession(user_id=user.id, title="t", state={}, agent_id=agent.id)
        db.add(sess)
        await db.flush()
        root = await service.create_job(db, user, agent=agent, prompt="Add /health to a/b", role="planner", session_id=sess.id)
        await db.commit()
    from app.agent.confirm import sign_confirm

    merge_token = sign_confirm("tool", {"slug": "composio-github", "tool": "merge_pull_request", "args": {"repo": "a/b", "number": 7, "head_sha": "a" * 40}}, ttl=3600)
    log = []

    async def agent_impl(db, user_, session_id, request_id, history, query, confirmations, **kw):
        job = kw["job"]
        log.append((job.role, job.depth, bool(confirmations)))
        ctx = RunContext(db=db, user=user_, connectors={}, agent=kw["workspace_agent"], job=job, progress=kw["progress"])
        if job.role == "planner":
            if confirmations:
                return {"text": "Merged PR #7 after your approval."}
            if "delegated jobs finished" not in query:
                await delegate_job(ctx, "coder", "Build /health on agent/health and open a PR")
                return {"text": "Plan ready; coder is building.", "jobs_started": ctx.jobs_started}
            if "reviewer" not in query:
                await delegate_job(ctx, "reviewer", "Review a/b#7")
                return {"text": "PR open; reviewer is checking.", "jobs_started": ctx.jobs_started}
            return {"text": "Review passed. Merge needs your approval.", "pending_confirms": [{"token": merge_token, "title": "Merge a/b#7"}]}
        if job.role == "coder":
            await kw["progress"].record("pr", "Pull request: https://github.com/a/b/pull/7", {"url": "https://github.com/a/b/pull/7"})
            return {"text": "Opened https://github.com/a/b/pull/7"}
        return {"text": "LGTM, commented on #7"}

    ran = await _drain(factory, agent_impl, user.id)
    assert [r for r, _, _ in log] == ["planner", "coder", "planner", "reviewer", "planner"]
    assert ran[-1][1] == "waiting_approval"
    async with factory() as db:
        top = await db.get(AgentJob, root.id)
        assert top.status == "waiting_approval"
        tree = await service.tree(db, user, root.id)
        assert {j["role"] for j in tree["jobs"]} == {"planner", "coder", "reviewer"}
        assert all(j["depth"] == 2 for j in tree["jobs"] if j["role"] != "planner")
        assert any(e["kind"] == "pr" for e in tree["events"])
        for ev in service.approve(top, merge_token):
            db.add(ev)
        await db.commit()
    ran = await _drain(factory, agent_impl, user.id)
    assert log[-1] == ("planner", 1, True)
    async with factory() as db:
        top = await db.get(AgentJob, root.id)
        assert top.status == "done" and "Merged" in top.result
        msgs = (await db.execute(select(ChatMessage).where(ChatMessage.session_id == sess.id))).scalars().all()
        assert len(msgs) == 2  # the approval request and the final result, both from the root
        assert {m.meta["job"]["id"] for m in msgs} == {str(root.id)}
        assert {m.meta["job"]["status"] for m in msgs} == {"waiting_approval", "done"}


async def test_scheduled_git_push_waits_for_approval_then_resumes(factory, monkeypatch):
    from app.agent.confirm import sign_confirm
    from app.jobs import service
    from app.models import AgentJob, ChatMessage, ScheduledTask
    from app.tasks import service as tasks

    user, agent = await _user_and_agent(factory)
    token = sign_confirm("tool", {"slug": "coding", "tool": "push_branch", "args": {"repo": "a/b", "branch": "agent/deps"}}, ttl=3600)

    async def fake_run(db, user_, session_id, request_id, history, query, confirmations=None, auto_confirm=False, workspace_agent=None, **kw):
        assert auto_confirm is True
        return {"text": "Bumped deps; push is waiting.", "pending_confirms": [{"token": token, "title": "Push agent/deps to a/b"}], "used_tools": []}

    async def no_apps(*a, **k):
        return []

    monkeypatch.setattr(tasks, "run_deep_agent", fake_run)
    monkeypatch.setattr(tasks, "apps_from_used", no_apps)
    async with factory() as db:
        task = ScheduledTask(user_id=user.id, agent_id=agent.id, title="Deps", instruction="Bump deps in a/b", schedule_kind="once", status="active")
        db.add(task)
        await db.commit()
        u = await db.get(type(user), user.id)
        await tasks.execute_task(db, u, task, from_scheduler=False)
        job = (await db.execute(select(AgentJob).where(AgentJob.scheduled_task_id == task.id))).scalar_one()
        assert job.status == "waiting_approval" and job.kind == "scheduled"
        msg = (await db.execute(select(ChatMessage).where(ChatMessage.session_id == job.session_id, ChatMessage.role == "assistant"))).scalar_one()
        assert msg.meta["job"]["id"] == str(job.id) and "Push agent/deps to a/b" in msg.content and "go ahead" in msg.content
        for ev in service.approve(job, token):
            db.add(ev)
        await db.commit()
        job_id = job.id

    seen = []

    async def resume(db, user_, session_id, request_id, history, query, confirmations, **kw):
        seen.append((kw["auto_confirm"], confirmations))
        return {"text": "Pushed and opened https://github.com/a/b/pull/12"}

    await _drain(factory, resume, user.id)
    assert seen and seen[0][0] is True and seen[0][1][0]["tool"] == "push_branch"
    async with factory() as db:
        assert (await db.get(AgentJob, job_id)).status == "done"


async def test_schedule_task_for_named_agent(factory):
    from app.agent.staff import schedule_task
    from app.models import ScheduledTask, User

    user, coder = await _user_and_agent(factory, name="Coder")
    async with factory() as db:
        u = await db.get(User, user.id)
        out = await schedule_task(db, u, {"prompt": "every day at 9am check CI on a/b", "agent_name": "coder"})
        assert out.get("created"), out
        row = (await db.execute(select(ScheduledTask).where(ScheduledTask.user_id == user.id))).scalar_one()
        assert row.agent_id == coder.id
        bad = await schedule_task(db, u, {"prompt": "tomorrow 9am x", "agent_name": "Nobody"})
        assert "No agent named" in bad["error"]


async def test_concurrent_schedulers_advance_once_and_queue_with_history(factory, monkeypatch):
    import asyncio
    from datetime import datetime, timedelta, timezone
    from app.jobs import worker, runner
    from app.tasks import scheduler
    from app.models import AgentJob, ScheduledRun, ScheduledTask
    from app.connectors import server_box

    user, agent = await _user_and_agent(factory)
    monkeypatch.setattr(scheduler, "SessionLocal", factory)
    monkeypatch.setattr(server_box, "enabled", lambda: True)
    async with factory() as db:
        task = ScheduledTask(user_id=user.id, agent_id=agent.id, title="Daily", instruction="Check mail",
                             schedule_kind="daily", next_run_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        db.add(task)
        await db.commit()
    await asyncio.gather(scheduler.tick(), scheduler.tick())
    async with factory() as db:
        job = (await db.scalars(select(AgentJob).where(AgentJob.scheduled_task_id == task.id))).one()
        assert job.status == "queued" and job.dispatch_key.startswith("schedule:")
        assert (await db.get(ScheduledTask, task.id)).next_run_at > datetime.now(timezone.utc)
    picks = await worker.claim(factory, 50, tokens=True)
    lease = next(token for jid, _, token in picks if jid == job.id)

    async def fake(*args, **kwargs):
        assert server_box.active() and kwargs["auto_confirm"]
        return {"text": "Inbox is clear."}

    assert await runner.run_job(job.id, factory, fake, lease=lease) == "done"
    assert not server_box.active()
    async with factory() as db:
        row = (await db.scalars(select(ScheduledRun).where(ScheduledRun.job_id == job.id))).one()
        assert row.status == "succeeded" and row.result == "Inbox is clear."
        assert (await db.get(ScheduledTask, task.id)).run_count == 1


async def test_cross_replica_admission_and_stale_result_fencing(factory, monkeypatch):
    import asyncio
    from app.jobs import worker, service
    from app.jobs.dispatch import LostClaim
    from app.models import AgentJob
    from sqlalchemy import update

    user, agent = await _user_and_agent(factory)
    monkeypatch.setattr(worker, "MAX_PER_USER", 1)
    async with factory() as db:
        jobs = [service.new_job(user.id, agent=agent, prompt="test") for _ in range(10)]
        db.add_all(jobs)
        await db.commit()
    batches = await asyncio.gather(*(worker.claim(factory, 2, tokens=True) for _ in range(4)))
    [(jid, _, token)] = [p for batch in batches for p in batch if p[1] == user.id]
    async with factory() as old:
        old.info["job_claim"] = (jid, token)
        stale = await old.get(AgentJob, jid)
        async with factory() as new:
            await new.execute(update(AgentJob).where(AgentJob.id == jid).values(lease_token=uuid.uuid4()))
            await new.commit()
        stale.status = "done"
        with pytest.raises(LostClaim):
            await old.commit()
    async with factory() as db:
        assert (await db.get(AgentJob, jid)).status == "running"
        await db.execute(update(AgentJob).where(AgentJob.user_id == user.id).values(status="cancelled"))
        await db.commit()


async def test_distinct_computer_owners_cannot_share_one_user(factory):
    from app.jobs.computer_lock import JobComputer
    uid = (await _user_and_agent(factory))[0].id
    a, b = JobComputer(uid, factory=factory), JobComputer(uid, factory=factory)
    await a.ensure()
    try:
        assert not await b.acquire_db()
    finally:
        await a.close()
    await b.ensure()
    await b.close()


async def test_pool_routing_and_budget_deny_before_provision(factory, monkeypatch):
    from app.config import get_settings
    from app.jobs import service, worker
    from app.jobs.metrics import snapshot
    from app.jobs.computer_lock import JobComputer
    from app.models import ComputerTurn, AgentJob
    from connector_core import ToolError
    user, agent = await _user_and_agent(factory)
    cfg = get_settings()
    monkeypatch.setattr(cfg, "daily_computer_seconds", 10)
    async with factory() as db:
        job = service.new_job(user.id, agent=agent, prompt="Browser", kind="scheduled")
        job.pool_hint = "computer"
        db.add(job)
        db.add(ComputerTurn(user_id=user.id, token=uuid.uuid4(), provider="e2b", seconds=12))
        await db.commit()
    monkeypatch.setattr(cfg, "job_pool", "connector")
    assert job.id not in {x[0] for x in await worker.claim(factory, 10)}
    assert any(q["pool"] == "computer" and q["ready"] for q in (await snapshot(factory))["queues"])
    monkeypatch.setattr(cfg, "job_pool", "computer")
    assert job.id in {x[0] for x in await worker.claim(factory, 10)}
    with pytest.raises(ToolError, match="Daily computer"):
        await JobComputer(user.id, factory=factory).ensure()
    async with factory() as db:
        (await db.get(AgentJob, job.id)).status = "cancelled"
        await db.commit()


async def test_synchronized_burst(factory, monkeypatch):
    """Synthetic scheduling benchmark. Use only a disposable, dedicated test database."""
    import asyncio
    from datetime import datetime, timezone
    from time import monotonic
    from app.tasks import scheduler
    from app.models import AgentJob, ScheduledTask
    from sqlalchemy import func

    count = int(os.getenv("CHECKME_BURST_SIZE", "100"))
    user, agent = await _user_and_agent(factory)
    monkeypatch.setattr(scheduler, "SessionLocal", factory)
    now = datetime.now(timezone.utc)
    async with factory() as db:
        db.add_all([ScheduledTask(user_id=user.id, agent_id=agent.id, title=str(i), instruction="Test",
                                  next_run_at=now) for i in range(count)])
        await db.commit()
    start = monotonic()
    async def drain():
        while await scheduler.tick():
            await asyncio.sleep(0)
    await asyncio.gather(*(drain() for _ in range(4)))
    print(f"{count} synchronized schedules queued in {monotonic()-start:.2f}s")
    async with factory() as db:
        assert await db.scalar(select(func.count(func.distinct(AgentJob.dispatch_key))).where(
            AgentJob.user_id == user.id, AgentJob.status == "queued")) == count
        from sqlalchemy import delete
        await db.execute(delete(AgentJob).where(AgentJob.user_id == user.id))
        await db.commit()


async def test_redis_wakeup_after_commit_only(factory, monkeypatch):
    import asyncio
    from redis.asyncio import Redis
    from app import cache
    from app.jobs import dispatch, service, worker

    url = os.getenv("CHECKME_TEST_REDIS_URL")
    if not url:
        pytest.skip("requires isolated CHECKME_TEST_REDIS_URL")
    redis = Redis.from_url(url)
    monkeypatch.setattr(cache, "get_redis", lambda: redis)
    monkeypatch.setattr(dispatch, "CHANNEL", f"test:{uuid.uuid4()}")
    monkeypatch.setattr(worker, "_wake", asyncio.Event())
    monkeypatch.setattr(dispatch, "workflow_ready", asyncio.Event())
    user, agent = await _user_and_agent(factory)
    remote = asyncio.Event()
    local_wake = worker.wake

    def observe_wake():
        if asyncio.current_task() is listener:
            remote.set()
        local_wake()

    monkeypatch.setattr(worker, "wake", observe_wake)
    listener = asyncio.create_task(dispatch.listen())
    try:
        async with asyncio.timeout(4):
            while not (await redis.pubsub_numsub(dispatch.CHANNEL))[0][1]:
                await asyncio.sleep(0.01)
        async with factory() as db:
            row = service.new_job(user.id, agent=agent, prompt="Notification")
            db.add(row)
            await db.flush()
            assert not worker._wake.is_set()
            await db.commit()
            assert worker._wake.is_set()
            worker._wake.clear()
            # The listener receives the message independently of the local event.
            await asyncio.wait_for(remote.wait(), 3)
            row.status = "cancelled"
            await db.commit()
    finally:
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
        await redis.aclose()


async def test_watch_api_push_poll_race_and_tenant_boundary(factory, monkeypatch):
    import asyncio
    import httpx
    from fastapi import FastAPI
    from app.automations import sources, routes
    from app.models import AgentJob, Automation

    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.include_router(routes.webhook_router, prefix="/api")
    owner, agent = await _user_and_agent(factory)
    other, _ = await _user_and_agent(factory)

    async def db():
        async with factory() as conn:
            yield conn

    app.dependency_overrides[routes.get_db] = db
    app.dependency_overrides[routes.current_user] = lambda: owner

    async def validated(url):
        return "93.184.216.34"

    monkeypatch.setattr(sources, "public_target", validated)
    monkeypatch.setattr(routes, "wake", lambda: None)
    row = {"id": "one", "stock": 100, "velocity": 9}

    async def feed(*args):
        return [dict(row)]

    monkeypatch.setattr(sources, "read_source", feed)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        res = await c.post(
            "/api/automations/watches",
            json={
                "name": "Stock",
                "trigger_type": "source",
                "trigger": "",
                "action": "Summarize",
                "agent_id": str(agent.id),
                "source": {
                    "kind": "multi",
                    "target": "https://example.org/data",
                    "token": "private-feed-token",
                    "rules": [
                        {"field": "stock", "op": "lt", "value": "20"},
                        {"field": "velocity", "op": "gt", "value": "5"},
                    ],
                },
            },
        )
        assert res.status_code == 200, res.text
        obj = res.json()
        aid = obj["id"]
        check = f"/api/automations/{aid}/check"
        hook = f"/api/webhooks/watches/{aid}"
        h = {"X-Checkme-Secret": obj["secret"], "Idempotency-Key": "first"}
        assert (await c.post(hook, json=row)).status_code == 403
        assert (await c.post(check)).json()["watch"]["baseline"]
        listing = (await c.get("/api/automations")).text
        assert "private-feed-token" not in listing and obj["secret"] not in listing
        app.dependency_overrides[routes.current_user] = lambda: other
        assert (await c.post(check)).status_code == 404
        app.dependency_overrides[routes.current_user] = lambda: owner
        row["stock"] = 9
        r = await asyncio.gather(c.post(hook, json=row, headers=h), c.post(hook, json=row, headers=h), c.post(check))
        assert any(x.json().get("duplicate") for x in r)
        async with factory() as session:
            jobs = list(await session.scalars(select(AgentJob).where(AgentJob.user_id == owner.id)))
            assert len(jobs) == 1 and jobs[0].meta["requires_approval"] and jobs[0].kind == "event"
            assert (await session.get(Automation, aid)).state["fired"] == 1
        row["stock"] = 35
        await c.post(check)
        row["stock"] = 15
        async with factory() as session:
            a = await session.get(Automation, aid)
            a.state = {**a.state, "next": 0}
            await session.commit()
        assert sum(await asyncio.gather(sources.run_due(factory), sources.run_due(factory))) == 1
        assert (await c.patch(f"/api/automations/{aid}", json={"enabled": False})).status_code == 200
        assert (await c.post(hook, json=row, headers=h)).status_code == 404
        assert (await c.delete(f"/api/automations/{aid}")).status_code == 200


@pytest.mark.parametrize("kind", ["shopify", "gmail", "drive", "sheets", "database", "multi", "api", "sales"])
async def test_source_delivery_to_worker(factory, monkeypatch, kind):
    """Use real watch persistence, delivery validation, queue, lease and outcome with synthetic records."""
    import base64
    import hmac
    import json
    from app.automations import sources, routes
    from app.jobs import worker, runner
    from app.models import Account, AgentJob, Automation

    user, agent = await _user_and_agent(factory)

    async def public(_):
        return "93.184.216.34"

    monkeypatch.setattr(sources, "public_target", public)
    target = {"shopify": "demo.myshopify.com", "sheets": "sheet123", "drive": "drive123", "gmail": "in:inbox"}.get(
        kind, "https://example.org"
    )
    opts = dict(kind=kind, target=target, path="A1:B10", account=user.email, signing_key="test-only", token="fake")
    if kind == "multi":
        opts["rules"] = [dict(field="stock", op="lt", value="20"), dict(field="velocity", op="gt", value="2")]
    if kind == "sales":
        opts["rules"] = [dict(field="revenue", op="drop_pct", value="20")]
    async with factory() as db:
        db.add(Account(user_id=user.id, email=user.email, subject=str(user.id), provider="google"))
        await db.commit()
        body = routes.WatchIn(trigger_type="source", source=opts, name="Watch " + kind, action="Report only")
        created = await sources.create(db, user, agent, body)
        aid = created["id"]
        row = await db.get(Automation, aid)
        record = dict(id="1", stock=12, velocity=9, revenue=75)
        if kind == "shopify":
            record = {"id": 1, "total_price": "1999", "name": "order", "currency": "USD"}
        if kind == "sales":
            await sources.apply(db, row, [dict(record, revenue=100)], "poll", "baseline")
        raw = json.dumps(record).encode()
        headers = {"x-checkme-secret": created["secret"], "idempotency-key": "first"}
        if kind == "shopify":
            headers = {
                "x-shopify-hmac-sha256": base64.b64encode(hmac.digest(b"test-only", raw, "sha256")).decode(),
                "x-shopify-shop-domain": target,
                "x-shopify-topic": "orders/create",
                "x-shopify-webhook-id": "test",
            }
        if kind in ("drive", "sheets", "gmail"):
            row.state = {
                **row.state,
                "baseline": True,
                "channel_id": "channel",
                "channel_hash": sources.service._secret_hash("channel-only"),
            }
            await db.commit()
            if kind == "gmail":
                from app.config import get_settings

                monkeypatch.setattr(get_settings(), "gmail_watch_push_secret", "relay-only")
                encoded = base64.urlsafe_b64encode(json.dumps({"emailAddress": user.email}).encode()).decode()
                await sources.gmail_push(db, {"message": {"messageId": "123", "data": encoded}}, "relay-only")
            else:
                headers = {
                    "x-goog-channel-id": "channel",
                    "x-goog-channel-token": "channel-only",
                    "x-goog-message-number": "7",
                }
                assert (await sources.deliver(db, aid, headers, b""))["refresh"]

            async def provider(*args):
                return [record]

            monkeypatch.setattr(sources, "read_source", provider)
            assert row.state["pending"]
            out = await sources.poll(db, row)
        else:
            out = await sources.deliver(db, aid, headers, raw)
            assert (await sources.deliver(db, aid, headers, raw))["duplicate"]
        job_id = uuid.UUID(out["job_id"])

    async def proceed(*args):
        return None

    async def respond(*args, **kw):
        assert kw["untrusted_input"] and not kw["auto_confirm"]
        assert "watch_records" in kw["job"].prompt
        return {"text": "Matched " + kind}

    monkeypatch.setattr(runner, "_triage_event", proceed)
    claims = await worker.claim(factory, 100, tokens=True)
    lease = next(token for jid, uid, token in claims if jid == job_id and uid == user.id)
    assert await runner.run_job(job_id, factory, respond, lease=lease) == "done"
    async with factory() as db:
        assert (await db.get(AgentJob, job_id)).result == "Matched " + kind
        await sources.service.delete(db, user, aid)


@pytest.mark.asyncio
async def test_watch_key_upgrade(factory, monkeypatch):
    from app.automations import sources
    from app.models import Automation
    from app.security import encrypt

    user, agent = await _user_and_agent(factory)
    settings = sources.get_settings()
    monkeypatch.setattr(settings, "token_encryption_key", "api-local-test")
    monkeypatch.setattr(settings, "watch_encryption_key", "shared-test")
    credentials = {"token": "demo-only", "signing": "test-signature"}
    async with factory() as db:
        row = Automation(user_id=user.id, agent_id=agent.id, trigger_type="source", trigger="api", action="sample",
                         name="key upgrade", state={"private": encrypt(credentials), "failures": 2, "next": 99})
        db.add(row)
        await db.commit()
        await sources.upgrade_watch_keys(factory)
        await db.refresh(row)
        value = row.state["private"]
        assert value.startswith("w1:") and "demo-only" not in value and row.state["next"] == 0
        monkeypatch.setattr(settings, "token_encryption_key", "worker-local-test")
        assert sources.unseal(value) == credentials
        await sources.upgrade_watch_keys(factory)
        await db.refresh(row)
        assert row.state["private"] == value
        monkeypatch.setattr(settings, "watch_encryption_key", "unexpected")
        assert sources.unseal(value) == {}


@pytest.mark.asyncio
async def test_processing_cost_records_are_scoped(factory, monkeypatch):
    from app import costs
    from app.agent import usage
    user, _ = await _user_and_agent(factory)
    other, _ = await _user_and_agent(factory)
    monkeypatch.setattr(costs.get_settings(),"e2b_usd_per_second",.000148)
    async with costs.track(factory):
        costs.begin(user.id,"scheduled","no prompt stored")
        usage.add("gpt-6-luna",1000,100,500)
        costs.decision({"input_tokens":100})
        costs.sandbox()
        costs.CURRENT.get()["started"] -= 5
    async with factory() as db:
        report=await costs.report(db,user.id,1)
        record=report["recent"][0]
        assert record["llm"]==pytest.approx(.000105)
        assert record["decisions"]==pytest.approx(.00001)
        assert record["e2b"]>=.00074
        assert "no prompt stored" not in str(report)
        assert not (await costs.report(db,other.id,1))["recent"]


async def test_scoped_search_keeps_small_connector_in_large_catalog(factory, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.models import ToolIndex, DIMS
    from app.routing import select as routing

    monkeypatch.setattr(routing, "embed_one", AsyncMock(return_value=[1.0] + [0.0] * (DIMS - 1)))
    async with factory() as db:
        conns = [SimpleNamespace(id=i, slug=s, server_key=str(uuid.uuid4()), alias="", name=s)
                 for i, s in enumerate(["store", "warehouse", "excluded"])]
        for conn, n in zip(conns, [250, 4, 20]):
            for i in range(n):
                db.add(ToolIndex(server_key=conn.server_key, tool_name=f"list_sales_{i}", description="sales",
                                 group="sales", input_schema={}, search_text="sales revenue" if n > 5 else "sales"))
        await db.flush()
        hits = await routing.search_tools(db, conns[:2], "sales revenue", 40)
        assert len(hits) == 40
        assert {h.slug for h in hits} == {"store", "warehouse"}


async def test_live_connector_membership_and_removed_tool(factory, monkeypatch):
    from unittest.mock import AsyncMock

    from sqlalchemy import delete, update

    from app.agent import connector_plan, deep
    from app.models import AgentConnector, Connector, DIMS, ToolIndex, WorkspaceAgent
    from app.routing import select as routing

    user, agent = await _user_and_agent(factory)
    monkeypatch.setattr(routing, "embed_one", AsyncMock(return_value=[1.0]+[0.0]*(DIMS-1)))
    async with factory() as db, factory() as admin:
        ctx = deep.RunContext(db=db, user=user, agent=agent, connectors={}, call_impl=AsyncMock())
        slug = "shop"
        key = "mcp:" + str(uuid.uuid4())
        conn = Connector(user_id=user.id, name=slug, slug=slug, provider="mcp", kind="mcp", server_key=key, health="ok")
        admin.add(conn)
        admin.add(ToolIndex(server_key=key, tool_name="list_sales", description="sales", group="shop",
                            input_schema={}, read_only=True, search_text="sales"))
        await admin.commit()
        assert (await deep.search_user_tools(ctx,"sales"))[0]["tool_name"] == "list_sales"
        await admin.execute(delete(ToolIndex).where(ToolIndex.server_key==key))
        await admin.commit()
        assert (await deep.call_user_tool(ctx,slug,"list_sales",{}))["not_run"]
        other=WorkspaceAgent(user_id=user.id,name="Other",focus="other",kind="custom")
        admin.add(other)
        await admin.flush()
        admin.add(AgentConnector(agent_id=other.id,connector_id=conn.id))
        await admin.commit()
        assert (await deep.call_user_tool(ctx,slug,"list_sales",{}))["not_run"]
        assert slug not in ctx.connectors
        await admin.execute(delete(AgentConnector).where(AgentConnector.connector_id==conn.id))
        await admin.commit()
        await connector_plan.refresh(ctx,discover=True)
        assert slug in ctx.connectors
        await admin.execute(update(Connector).where(Connector.id==conn.id).values(enabled=False))
        await admin.commit()
        assert (await deep.call_user_tool(ctx,slug,"list_sales",{}))["not_run"]
        await admin.delete(conn)
        await admin.commit()
        replacement=Connector(user_id=user.id,name=slug,slug=slug,provider="mcp",kind="mcp",server_key=key,health="ok")
        admin.add(replacement)
        await admin.commit()
        assert (await deep.call_user_tool(ctx,slug,"list_sales",{}))["not_run"]
        await connector_plan.refresh(ctx,discover=True)
        assert ctx.connectors[slug].id==replacement.id
        ctx.call_impl.assert_not_awaited()
