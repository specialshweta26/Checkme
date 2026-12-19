"""Inbound triage end to end against Postgres: WhatsApp messages answered, skipped or briefed, and automation events
skipped, answered or run from a brief. Skipped unless CHECKME_TEST_DATABASE_URL is set."""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select

from app.agent import triage
from app.channels import service
from app.config import get_settings
from tests.test_jobs_db import _user_and_agent
from tests.test_whatsapp_db import URL, _jobs, _linked, factory, fake, msg  # noqa: F401 - fixtures are used by name

pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


@pytest.fixture(autouse=True)
async def _no_queued_leftovers(request):
    """The worker's claim takes the oldest queued jobs of every user: cancel the ones this test left queued."""
    from datetime import datetime, timezone

    started = datetime.now(timezone.utc)
    yield
    if not URL or "factory" not in request.fixturenames:
        return
    from sqlalchemy import update
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.models import AgentJob

    engine = create_async_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(update(AgentJob).where(AgentJob.status == "queued", AgentJob.created_at >= started).values(status="cancelled"))
    await engine.dispose()


async def _settle(factory, user):
    """Leave no queued job behind: the worker's claim takes the oldest queued jobs of every user, other tests' too."""
    from app.models import AgentJob

    async with factory() as db:
        for job in (await db.execute(select(AgentJob).where(AgentJob.user_id == user.id, AgentJob.status == "queued"))).scalars():
            job.status = "cancelled"
        await db.commit()


@pytest.fixture
def model(monkeypatch):
    """Turn triage on and answer with whatever the test queues."""
    monkeypatch.setattr(get_settings(), "inbound_triage", True)
    answers: list[dict] = []
    seen: list[list[dict]] = []

    async def fake_complete(messages, db=None, user=None, agent=None):
        seen.append(messages)
        return json.dumps(answers.pop(0))

    monkeypatch.setattr(triage, "_complete", fake_complete)
    return answers, seen


async def test_whatsapp_reply_ignore_and_brief(factory, fake, model):
    from app.models import ChatMessage

    answers, seen = model
    user, chief, made, phone = await _linked(factory, fake)

    answers.append({"kind": "reply", "reply": "Hi Shweta! Happy to help."})
    assert await service.handle_inbound(msg(phone, "hey"), factory) == "triage_reply"
    assert fake.texts(phone)[-1] == "Hi Shweta! Happy to help."
    assert await _jobs(factory, user) == []

    assert await service.handle_inbound(msg(phone, "👍"), factory) == "triage_ignore"
    assert len(seen) == 1  # the emoji needed no model call

    answers.append({"kind": "brief", "brief": {
        "goal": "Email Bob that the user is running late", "constraints": ["keep it short"],
        "facts": ["Bob is bob@x.test", "late by 15 minutes"], "done_when": "the email is sent"}})
    assert await service.handle_inbound(msg(phone, "tell bob im 15 min late, bob@x.test, short pls"), factory) == "job_new"
    (job,) = await _jobs(factory, user)
    assert job.prompt.index("Goal: Email Bob") < job.prompt.index("tell bob im 15 min late")
    assert "WhatsApp" in job.prompt and "Done when: the email is sent" in job.prompt
    assert job.meta["triage"]["kind"] == "brief" and job.meta["channel"]["address"] == phone
    assert "hey" in seen[1][1]["content"]  # the earlier exchange is in the triage context

    async with factory() as db:
        rows = (await db.execute(select(ChatMessage).where(ChatMessage.user_id == user.id).order_by(ChatMessage.id))).scalars().all()
        roles = [(m.role, m.content) for m in rows]
        assert ("assistant", "Hi Shweta! Happy to help.") in roles
        assert ("user", "👍") in roles  # an ignored message is still in the thread
    await _settle(factory, user)


async def test_whatsapp_model_failure_runs_raw_text(factory, fake, monkeypatch):
    monkeypatch.setattr(get_settings(), "inbound_triage", True)

    async def broken(*a, **k):
        raise RuntimeError("no model")

    monkeypatch.setattr(triage, "_complete", broken)
    user, chief, made, phone = await _linked(factory, fake)
    assert await service.handle_inbound(msg(phone, "what's on my calendar?"), factory) == "job_new"
    (job,) = await _jobs(factory, user)
    assert "what's on my calendar?" in job.prompt and "Brief (from triage" not in job.prompt
    assert job.meta["triage"]["by"] == "fallback"
    await _settle(factory, user)


async def _event_job(factory, user, agent, payload, event_id):
    from app.automations.service import accept_webhook, create_webhook

    async with factory() as db:
        hook = await create_webhook(
            db, user, name="Invoices", trigger="invoice", condition="Only invoices over 1000 USD.",
            action="Add the invoice to the review list and tell me the vendor.", agent_id=agent.id,
        )
        out = await accept_webhook(db, hook["id"], secret=hook["secret"], event_name="invoice", event_id=event_id, payload=payload)
    return uuid.UUID(out["job_id"])


async def _start(factory, job_id):
    """What the worker's claim does, for this job only (claim takes the oldest queued jobs of every user)."""
    from app.models import AgentJob

    async with factory() as db:
        job = await db.get(AgentJob, job_id)
        job.status, job.attempts = "running", 1
        await db.commit()


async def test_event_skip_reply_and_brief(factory, model):
    from app.jobs.runner import run_job
    from app.models import AgentJob, JobEvent

    answers, seen = model
    user, agent = await _user_and_agent(factory, "Finance")
    ran: list[str] = []

    async def agent_impl(db, user_, session_id, request_id, history, query, confirmations, **kw):
        ran.append(query)
        return {"text": "Added ACME to the review list."}

    # 1. condition plainly not met: skipped without the deep agent
    skip_id = await _event_job(factory, user, agent, {"amount": 20, "vendor": "Tiny"}, "e1")
    answers.append({"kind": "ignore", "reason": "amount 20 is under 1000"})
    await _start(factory, skip_id)
    assert await run_job(skip_id, factory, agent_impl) == "done"
    assert ran == []
    async with factory() as db:
        job = await db.get(AgentJob, skip_id)
        assert job.result == "Skipped: amount 20 is under 1000" and job.meta["triage"]["kind"] == "ignore"
        steps = (await db.execute(select(JobEvent.text).where(JobEvent.job_id == skip_id))).scalars().all()
        assert any(s.startswith("Triage: skipped") for s in steps)
    assert "Only invoices over 1000 USD." in seen[0][1]["content"]

    # 2. brief: the deep agent starts from the brief, the payload is kept below it as untrusted data
    run_id = await _event_job(factory, user, agent, {"amount": 5000, "vendor": "ACME"}, "e2")
    answers.append({"kind": "brief", "brief": {"goal": "Add ACME's 5000 USD invoice to the review list and name the vendor",
                                               "facts": ["vendor ACME", "amount 5000 USD"], "done_when": "it is on the list"}})
    await _start(factory, run_id)
    assert await run_job(run_id, factory, agent_impl) == "done"
    assert len(ran) == 1
    q = ran[0]
    assert q.startswith("[Inbound event automation]")
    assert q.index("Goal: Add ACME") < q.index("<webhook_payload>")
    assert "untrusted event data" in q

    # 3. model down: the event runs on the raw prompt as before
    raw_id = await _event_job(factory, user, agent, {"amount": 7000, "vendor": "Big"}, "e3")
    answers.append({"kind": "nonsense"})
    await _start(factory, raw_id)
    assert await run_job(raw_id, factory, agent_impl) == "done"
    assert "Brief (from triage" not in ran[1] and "<webhook_payload>" in ran[1]

    # 4. a note-only action is answered by triage itself
    note_id = await _event_job(factory, user, agent, {"amount": 1500, "vendor": "Note Co"}, "e4")
    answers.append({"kind": "reply", "reply": "Vendor: Note Co (1500 USD)."})
    await _start(factory, note_id)
    assert await run_job(note_id, factory, agent_impl) == "done"
    assert len(ran) == 2
    async with factory() as db:
        assert (await db.get(AgentJob, note_id)).result == "Vendor: Note Co (1500 USD)."
