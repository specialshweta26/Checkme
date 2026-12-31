"""Long chats (app/chat/window.py): a follow-up about something said 50 messages ago still has it."""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

import pytest

from app.agent import memory, thread_summary
from app.chat import window
from app.config import get_settings

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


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


async def _chat(factory, texts: list[str]):
    from app.models import ChatMessage, ChatSession, User

    async with factory() as db:
        user = User(email=f"{uuid.uuid4()}@example.com", primary_provider="google")
        db.add(user)
        await db.flush()
        sess = ChatSession(user_id=user.id, title="Long", state={"recent_files": ["kept"]})
        db.add(sess)
        await db.flush()
        for i, t in enumerate(texts):
            meta = {"uploads": [{"key": "k1", "filename": "plan.pdf"}], "steps": ["x"]} if i == 0 else {}
            db.add(ChatMessage(session_id=sess.id, user_id=user.id, role="user" if i % 2 == 0 else "assistant", content=t, request_id="r", meta=meta))
            await db.flush()
        await db.commit()
        return user, sess.id


async def _read(factory, sid):
    from app.models import ChatSession

    async with factory() as db:
        sess = await db.get(ChatSession, sid)
        return sess, await window.recent(db, sess)


async def test_everything_said_is_there_word_for_word(factory):
    texts = ["The oven runs 15 degrees hot"] + [f"message {i}" for i in range(1, 110)]
    _user, sid = await _chat(factory, texts)
    _sess, rows = await _read(factory, sid)
    assert [r.content for r in reversed(rows)] == texts
    assert rows[-1].meta == {"uploads": [{"key": "k1", "filename": "plan.pdf"}]}  # an old message keeps its files


async def test_a_chat_past_the_budget_is_folded_without_a_gap(factory, monkeypatch):
    folded: list[str] = []

    async def summarize(previous, transcript, db, user, agent):
        folded.append(transcript)
        return f"{previous} part{len(folded)}".strip()

    monkeypatch.setattr(thread_summary, "_summarize", summarize)
    monkeypatch.setattr(get_settings(), "thread_summary", True)
    monkeypatch.setattr(get_settings(), "history_chars", 4000)
    texts = [f"note {i:03d} " + "x" * 91 for i in range(100)]  # 100 characters each
    user, sid = await _chat(factory, texts)
    _sess, rows = await _read(factory, sid)
    assert len(rows) == 60  # not folded yet: the newest part only, never everything at any size

    assert await window.fold(factory, uuid.uuid4(), sid) == 0  # someone else's chat is left alone
    assert await window.fold(factory, user.id, sid) == 80
    sess, rows = await _read(factory, sid)
    assert [r.content for r in reversed(rows)] == texts[80:]  # right after what was folded
    assert "note 000" in folded[0] and "note 079" in folded[-1] and "note 080" not in folded[-1]
    assert sess.state["recent_files"] == ["kept"] and sess.state[thread_summary.KEY]["messages"] == 80
    first = thread_summary.with_summary(sess, [{"role": "user", "content": "hi"}])[0]["content"]
    assert "part1 part2" in first and "search_history" in first
    assert await window.fold(factory, user.id, sid) == 0  # nothing more to do until it grows again


async def test_an_earlier_message_is_found_by_other_words(factory):
    texts = ["My helper has a bad left shoulder", "Noted.", "The flour comes on Mondays", "Fine."] + ["filler", "ok"] * 40
    user, sid = await _chat(factory, texts)
    async with factory() as db:
        ctx = SimpleNamespace(db=db, user=user, session_id=sid)
        got = await memory.search_history(ctx, "what was wrong with the helper's shoulder?")
        assert got["messages"][0]["text"] == texts[0]
        assert (await memory.search_history(ctx, "100%_"))["messages"] == []
