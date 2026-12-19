"""Worker contract end to end against Postgres: a delegated worker's question reaches the user through the root job and
the answer resumes the worker; a crash writes an incomplete report. Skipped unless CHECKME_TEST_DATABASE_URL is set."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.jobs import service as jobs
from app.models import JobEvent
from tests.test_jobs_db import URL, _user_and_agent, factory  # noqa: F401 - the fixture is used by name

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


async def _start(factory, job_id):
    from app.models import AgentJob

    async with factory() as db:
        job = await db.get(AgentJob, job_id)
        job.status, job.attempts = "running", (job.attempts or 0) + 1
        await db.commit()


async def _parent_and_children(factory, n=1):
    from app.models import ChatSession

    user, agent = await _user_and_agent(factory, "Lead")
    async with factory() as db:
        sess = ChatSession(user_id=user.id, title="t", state={}, agent_id=agent.id)
        db.add(sess)
        await db.flush()
        root = jobs.new_job(user.id, agent=agent, prompt="Ship the release notes", role="planner", session_id=sess.id)
        db.add(root)
        await db.flush()
        kids = []
        for i in range(n):
            kid = jobs.new_job(user.id, agent=agent, prompt=f"Draft part {i}", role="worker", parent=root)
            db.add(kid)
            kids.append(kid)
        root.status = "waiting_children"
        root.meta = {**root.meta, "children": [str(k.id) for k in kids]}
        await db.commit()
        return user, agent, root, kids


async def test_child_question_reaches_the_user_and_the_answer_resumes_it(factory):
    from app.jobs.runner import run_job
    from app.models import AgentJob, ChatMessage

    user, agent, root, (kid,) = await _parent_and_children(factory)
    queries = []

    async def agent_impl(db, user_, session_id, request_id, history, query, confirmations, **kw):
        queries.append(query)
        if len(queries) == 1:
            return {"text": "Which tone?", "question": {"question": "Formal or casual?", "options": ["Formal", "Casual"]}}
        return {"text": "Drafted in a casual tone."}

    await _start(factory, kid.id)
    assert await run_job(kid.id, factory, agent_impl) == "waiting_input"
    async with factory() as db:
        r = await db.get(AgentJob, root.id)
        assert r.status == "waiting_input"
        assert r.meta["question"]["from_job"] == str(kid.id) and r.meta["question"]["options"] == ["Formal", "Casual"]
        posted = (await db.execute(select(ChatMessage).where(ChatMessage.session_id == root.session_id))).scalars().all()
        assert any("Lead asks: Formal or casual?" in m.content for m in posted)
        # the user answers in the chat, exactly as for any job question
        for ev in jobs.followup(r, "Casual"):
            db.add(ev)
        await db.commit()
        assert r.status == "waiting_children"
        moved = await jobs.deliver_answers(db, user.id)
        await db.commit()
        assert [m.id for m in moved] == [kid.id]
        k = await db.get(AgentJob, kid.id)
        assert k.status == "queued" and "Casual" in k.meta["next_query"]

    await _start(factory, kid.id)
    assert await run_job(kid.id, factory, agent_impl) == "done"
    assert "Casual" in queries[1]
    async with factory() as db:
        r = await db.get(AgentJob, root.id)
        assert r.status == "queued" and "Drafted in a casual tone." in r.meta["next_query"]  # the parent continues


async def test_second_child_question_waits_its_turn(factory):
    from app.jobs.runner import run_job
    from app.models import AgentJob

    user, agent, root, kids = await _parent_and_children(factory, 2)

    async def asks(db, user_, session_id, request_id, history, query, confirmations, **kw):
        return {"text": "?", "question": {"question": f"About {query[-6:]}?", "options": ["Yes", "No"]}}

    for k in kids:
        await _start(factory, k.id)
        assert await run_job(k.id, factory, asks) == "waiting_input"
    async with factory() as db:
        r = await db.get(AgentJob, root.id)
        assert r.meta["question"]["from_job"] == str(kids[0].id)
        assert r.meta["child_questions"] == [str(kids[1].id)]
        for ev in jobs.answer(r, "Yes"):
            db.add(ev)
        await db.commit()
        await jobs.deliver_answers(db, user.id)
        await db.commit()
        r = await db.get(AgentJob, root.id)
        assert r.status == "waiting_input" and r.meta["question"]["from_job"] == str(kids[1].id)
        assert (await db.get(AgentJob, kids[0].id)).status == "queued"


async def test_crash_writes_an_incomplete_report(factory):
    from app.jobs.runner import run_job
    from app.models import AgentJob

    user, agent, root, (kid,) = await _parent_and_children(factory)

    async def boom(db, user_, session_id, request_id, history, query, confirmations, progress=None, **kw):
        await progress.emit("Opened the vendor portal")
        raise ConnectionError("portal refused the connection")

    await _start(factory, kid.id)
    assert await run_job(kid.id, factory, boom) == "failed"
    async with factory() as db:
        k = await db.get(AgentJob, kid.id)
        assert k.meta["outcome"]["state"] == "incomplete"
        assert "portal refused the connection" in k.error and "Next step:" in k.error
        assert k.meta["outcome"]["tried"] == ["Opened the vendor portal"]
        r = await db.get(AgentJob, root.id)
        assert r.status == "queued" and "Couldn't finish" in r.meta["next_query"]  # the parent reads the report


async def test_question_with_no_waiting_root_ends_incomplete(factory):
    from app.jobs.runner import run_job
    from app.models import AgentJob

    user, agent, root, (kid,) = await _parent_and_children(factory)
    async with factory() as db:
        (await db.get(AgentJob, root.id)).status = "done"
        await db.commit()

    async def asks(db, user_, session_id, request_id, history, query, confirmations, **kw):
        return {"text": "?", "question": {"question": "Which file?", "options": ["a", "b"]}}

    await _start(factory, kid.id)
    await run_job(kid.id, factory, asks)
    async with factory() as db:
        k = await db.get(AgentJob, kid.id)
        assert k.status == "failed" and "Which file?" in k.error


@pytest.mark.parametrize("finished", [False, True])
async def test_prose_give_up_becomes_an_incomplete_report(factory, monkeypatch, finished):
    from types import SimpleNamespace

    from app import llm
    from app.config import get_settings
    from app.jobs.runner import run_job
    from app.models import AgentJob

    monkeypatch.setattr(get_settings(), "worker_gave_up_check", True)
    answer = '{"finished": true}' if finished else (
        '{"finished": false, "root_cause": "The page host does not resolve", "tried": ["opened the link twice"], '
        '"next_step": "Send a working link"}')

    async def fake(messages, **kw):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer))])

    monkeypatch.setattr(llm, "chat_complete", fake)
    user, agent = await _user_and_agent(factory, "Reader")
    async with factory() as db:
        job = jobs.new_job(user.id, agent=agent, prompt="Read https://nope.invalid and quote it", role="worker")
        db.add(job)
        await db.commit()

    async def gives_up(db, user_, session_id, request_id, history, query, confirmations, **kw):
        return {"text": "I couldn't read the page: the host could not be reached."}

    await _start(factory, job.id)
    status = await run_job(job.id, factory, gives_up)
    async with factory() as db:
        j = await db.get(AgentJob, job.id)
        steps = [e.data.get("verdict") for e in (await db.execute(select(JobEvent).where(JobEvent.job_id == job.id))).scalars()
                 if (e.data or {}).get("step") == "gave_up_check"]
        assert steps == ["finished" if finished else "unfinished"]
        if finished:
            assert status == "done" and j.meta["outcome"] == {"state": "done"}
        else:
            assert status == "failed" and j.meta["outcome"]["root_cause"] == "The page host does not resolve"
            assert j.result.startswith("I couldn't read the page") and "Next step: Send a working link" in j.result
