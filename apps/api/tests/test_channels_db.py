"""Channels against Postgres: a second channel shares linking and routing with WhatsApp; the default channel and
proactive notify. Skipped unless CHECKME_TEST_DATABASE_URL is set."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import select, text

from app.channels import hooks, registry, service
from app.channels.provider import Inbound

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


class Echo(registry.Channel):
    id = "echo"
    label = "Echo"
    capabilities = registry.Capabilities(markup="plain")

    def __init__(self):
        self.sent = []

    def enabled(self):
        return True

    async def send(self, address, part):
        text_ = part.get("text") if part.get("type") != "buttons" else self.buttons_as_text(part)
        self.sent.append((address, text_))
        return "id"

    def texts(self, address):
        return [t for a, t in self.sent if a == address]


@pytest.fixture
async def factory():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.db import _migrate_channels, _migrate_jobs
    from app.models import Base

    engine = create_async_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
        await _migrate_jobs(conn)
        await _migrate_channels(conn)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def echo(monkeypatch):
    ch = registry.register(Echo())

    async def never(*a, **k):
        return False

    monkeypatch.setattr(service, "_limited", never)
    yield ch
    registry.unregister("echo")
    hooks.set_triage(None)


def msg(address, body, channel="echo") -> Inbound:
    return Inbound(message_id=uuid.uuid4().hex, address=address, kind="text", text=body, channel=channel)


async def _user(factory):
    from app.agents.service import ensure_default_agent
    from app.models import User

    async with factory() as db:
        user = User(email=f"{uuid.uuid4().hex[:8]}@x.test", primary_provider="google")
        db.add(user)
        await db.flush()
        await ensure_default_agent(db, user)
        await db.commit()
        return user


async def _linked(factory, echo, address=None):
    user = await _user(factory)
    async with factory() as db:
        out = await service.create_link_code(db, user, "echo")
        await db.commit()
    assert out["channel"] == "echo" and out["message"] == f"link {out['code']}"
    address = address or f"U{uuid.uuid4().hex[:20]}" + "x" * 60  # longer than the old 32-char column
    assert await service.handle_inbound(msg(address, f"link {out['code']}"), factory) == "linked"
    return user, address


async def test_link_route_and_dedupe_on_second_channel(factory, echo):
    from app.models import AgentJob, ChatSession

    user, addr = await _linked(factory, echo)
    assert "Echo is connected" in echo.texts(addr)[0]
    # the same code text from WhatsApp would not link: codes are per channel
    assert await service.handle_inbound(msg(addr, "/agents"), factory) == "agents"
    assert await service.handle_inbound(msg(addr, "summarise my day"), factory) == "job_new"
    async with factory() as db:
        job = (await db.execute(select(AgentJob).where(AgentJob.user_id == user.id))).scalar_one()
        assert job.meta["channel"]["type"] == "echo"
        assert job.prompt.startswith("[The user is messaging from Echo.")
        sess = await db.get(ChatSession, job.session_id)
        assert sess.state["channel"] == "echo" and sess.title.startswith("Echo · ")
        assert await service.claim_message(db, "m1", "echo") is True
        assert await service.claim_message(db, "m1", "echo") is False
        assert await service.claim_message(db, "m1", "other") is True
        await db.commit()


async def test_unknown_sender_and_code_from_other_channel(factory, echo):
    user = await _user(factory)
    async with factory() as db:
        wa_code = await service.create_link_code(db, user, "whatsapp")
        await db.commit()
    assert await service.handle_inbound(msg("Ustranger", "hello"), factory) == "unknown"
    assert "Connect Echo" in echo.texts("Ustranger")[0]
    assert await service.handle_inbound(msg("Ustranger", f"link {wa_code['code']}"), factory) == "link_invalid"


async def test_default_channel_and_notify(factory, echo):
    user, addr = await _linked(factory, echo)
    async with factory() as db:
        assert await service.notify_user(db, user.id, "hello") == "off"
        with pytest.raises(ValueError):
            await service.set_default(db, user, "whatsapp")  # not linked / not set up
        assert await service.set_default(db, user, "echo") == "echo"
        await db.commit()
    async with factory() as db:
        ov = await service.overview(db, user)
        assert ov["default_channel"] == "echo"
        row = next(c for c in ov["channels"] if c["id"] == "echo")
        assert row["default"] and len(row["links"]) == 1
        assert await service.notify_user(db, user.id, "**Watch** fired") == "sent"
        assert echo.texts(addr)[-1] == "Watch fired"
        assert await service.set_default(db, user, "") == ""
        assert await service.notify_user(db, user.id, "x") == "off"
        await db.commit()


async def test_triage_reply_ignore_and_brief(factory, echo):
    from app.models import AgentJob

    user, addr = await _linked(factory, echo)

    async def triage(db, user_, link, text_):
        if text_ == "thanks":
            return hooks.Decision("reply", "You're welcome!")
        if text_ == "ok":
            return hooks.Decision("ignore")
        return hooks.Decision("brief", "Goal: " + text_)

    hooks.set_triage(triage)
    assert await service.handle_inbound(msg(addr, "thanks"), factory) == "triage_reply"
    assert echo.texts(addr)[-1] == "You're welcome!"
    assert await service.handle_inbound(msg(addr, "ok"), factory) == "triage_ignore"
    assert await service.handle_inbound(msg(addr, "book a table"), factory) == "job_new"
    async with factory() as db:
        job = (await db.execute(select(AgentJob).where(AgentJob.user_id == user.id))).scalar_one()
        assert job.prompt.endswith("Goal: book a table")


async def test_job_answer_comes_back_on_the_channel_with_text_approvals(factory, echo):
    from app.agent.confirm import sign_confirm
    from app.jobs import worker
    from app.jobs.runner import run_job
    from app.models import AgentJob

    user, addr = await _linked(factory, echo)
    assert await service.handle_inbound(msg(addr, "email bob"), factory) == "job_new"
    async with factory() as db:
        job_id = (await db.execute(select(AgentJob.id).where(AgentJob.user_id == user.id))).scalar_one()
    await worker.claim(factory, 4)
    token = sign_confirm("tool", {"slug": "gmail", "tool": "send", "args": {}}, ttl=3600)

    async def agent_impl(db, user_, session_id, request_id, history, query, confirmations, **kw):
        if not confirmations:
            return {"text": "Drafted.", "pending_confirms": [{"token": token, "title": "Send email", "preview": "hi"}]}
        return {"text": "Sent."}

    assert await run_job(job_id, factory, agent_impl) == "waiting_approval"
    assert any("Reply YES to approve" in t for t in echo.texts(addr))
    assert await service.handle_inbound(msg(addr, "yes"), factory) == "job_approved"
    await worker.claim(factory, 4)
    assert await run_job(job_id, factory, agent_impl) == "done"
    assert echo.texts(addr)[-1] == "Sent."
