"""Rolling summary for long channel threads (app/agent/thread_summary.py)."""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.agent import thread_summary as ts
from app.config import get_settings

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
needs_db = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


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


def test_with_summary_puts_the_summary_first_and_drops_old_copies():
    sess = SimpleNamespace(state={ts.KEY: {"text": "- Wants a Goa trip in March"}})
    old = [
        {"role": "user", "content": f"{ts.HEAD}\nstale"}, {"role": "assistant", "content": ts.ACK},
        {"role": "user", "content": "hotels?"}, {"role": "assistant", "content": "Three options."},
    ]
    out = ts.with_summary(sess, old)
    assert out[0]["content"] == f"{ts.HEAD}\n- Wants a Goa trip in March\n{ts.LOOK_UP}" and out[1]["content"] == ts.ACK
    assert [m["content"] for m in out[2:]] == ["hotels?", "Three options."]
    assert ts.with_summary(SimpleNamespace(state={}), old)[0]["content"] == "hotels?"


@pytest.fixture
async def factory():
    from sqlalchemy import text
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


async def _thread(db, n):
    from app.models import ChatSession, User

    user = User(email=f"{uuid.uuid4().hex[:8]}@x.test", primary_provider="google")
    db.add(user)
    await db.flush()
    sess = ChatSession(user_id=user.id, title="WhatsApp", state={"channel": "whatsapp"})
    db.add(sess)
    await db.flush()
    await _add(db, sess, user, 0, n)
    return user, sess


async def _add(db, sess, user, start, n):
    from app.models import ChatMessage

    for i in range(start, start + n):
        db.add(ChatMessage(session_id=sess.id, user_id=user.id, role="user" if i % 2 == 0 else "assistant",
                           content=f"message {i}", request_id=f"r{i}"))
    await db.flush()


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setattr(get_settings(), "thread_summary", True)
    calls = []

    async def fake(previous, transcript, db, user, agent):
        calls.append((previous, transcript))
        return f"summary #{len(calls)}"

    monkeypatch.setattr(ts, "_summarize", fake)
    return calls


@needs_db
async def test_folds_only_past_the_window_and_rolls_forward(factory, model):
    from app.models import ChatMessage

    async with factory() as db:
        user, sess = await _thread(db, ts.KEEP + ts.EVERY - 1)
        assert await ts.refresh(db, sess) is False and not model  # not enough yet
        await _add(db, sess, user, ts.KEEP + ts.EVERY - 1, 1)
        assert await ts.refresh(db, sess) is True
        prev, transcript = model[0]
        assert prev == "" and "message 0" in transcript and f"message {ts.EVERY - 1}" in transcript
        assert f"message {ts.EVERY}" not in transcript  # the newest KEEP stay word for word
        first = ts.current(sess)
        assert first["text"] == "summary #1" and first["messages"] == ts.EVERY
        assert sess.state["channel"] == "whatsapp"

        assert await ts.refresh(db, sess) is False  # nothing new piled up
        await _add(db, sess, user, ts.KEEP + ts.EVERY, ts.EVERY)
        assert await ts.refresh(db, sess) is True
        prev, transcript = model[1]
        assert prev == "summary #1" and f"message {ts.EVERY}" in transcript and "message 0" not in transcript
        assert ts.current(sess)["messages"] == 2 * ts.EVERY
        await db.commit()
        rows = (await db.execute(select(ChatMessage.id).where(ChatMessage.session_id == sess.id).order_by(ChatMessage.id))).scalars().all()
        assert ts.current(sess)["upto"] == rows[-ts.KEEP - 1]


@needs_db
async def test_failure_leaves_the_thread_alone(factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "thread_summary", True)

    async def broken(*a, **k):
        raise RuntimeError("no model")

    monkeypatch.setattr(ts, "_summarize", broken)
    async with factory() as db:
        _, sess = await _thread(db, 40)
        assert await ts.refresh(db, sess) is False
        assert ts.KEY not in sess.state


@needs_db
async def test_whatsapp_job_starts_with_the_summary(factory, model, monkeypatch):
    from app.channels import provider, service
    from app.models import AgentJob, ChatSession
    from tests.test_whatsapp_db import FakeProvider, _jobs, _linked, msg

    async def never(*a, **k):
        return False

    fp = FakeProvider()
    provider.set_provider(fp)
    monkeypatch.setattr(service, "_limited", never)
    try:
        user, chief, made, phone = await _linked(factory, fp)
        assert await service.handle_inbound(msg(phone, "first message"), factory) == "job_new"
        (job,) = await _jobs(factory, user)
        async with factory() as db:
            sess = await db.get(ChatSession, job.session_id)
            (await db.get(AgentJob, job.id)).status = "done"  # the next message starts a new job
            await _add(db, sess, user, 0, 30)
            await db.commit()
        assert await service.handle_inbound(msg(phone, "and the hotel?"), factory) == "job_new"
        hist = (await _jobs(factory, user))[-1].meta["history"]
        assert hist[0]["content"].startswith(ts.HEAD) and "summary #1" in hist[0]["content"]
    finally:
        provider.set_provider(None)
