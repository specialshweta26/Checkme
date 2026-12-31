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


async def test_a_reply_is_saved_after_the_database_dropped_the_connection(factory):
    from sqlalchemy import select, text

    from app.chat.routes import _start_turn, _store, _usable
    from app.models import ChatMessage, ChatSession, User

    user, sid = await _chat(factory, ["hello"])
    async with factory() as db, factory() as admin:
        me, sess = await db.get(User, user.id), await db.get(ChatSession, sid)
        working = await _start_turn(db, sess, me.id, "r2", "what's next?")
        pid = await db.scalar(text("select pg_backend_pid()"))
        await admin.execute(text("select pg_terminate_backend(:p)"), {"p": pid})
        try:  # some step of the turn meets it and goes on without
            await db.scalar(text("select 1"))
        except Exception:  # noqa: BLE001
            pass
        await _usable(db, me, sess, working, None)
        await _store(db, sess, me.id, "r2", "what's next?", "The answer", {"request_id": "r2"}, working_message=working)
        assert me.id == user.id
    async with factory() as db:
        last = (await db.execute(select(ChatMessage).where(ChatMessage.session_id == sid).order_by(ChatMessage.id.desc()).limit(1))).scalar_one()
        assert last.content == "The answer" and last.meta["in_progress"] is False


async def test_a_request_not_to_save_holds_for_the_rest_of_the_chat(factory, monkeypatch):
    from sqlalchemy import select

    from app.agent import memory_extract
    from app.agents.service import ensure_default_agent
    from app.memory_engine import episodes, memoryx
    from app.models import ChatMessage, ChatSession, MemoryExtractJob, MemoryPassage, User

    learned: list[str] = []

    async def queue(db, user, agent, request_id):
        learned.append(f"memoryx {request_id}")

    async def episode(db, user, agent, user_text, assistant_text, *, session_id=None):
        learned.append(f"episode {user_text}")

    monkeypatch.setattr(memoryx, "queue_chat", queue)
    monkeypatch.setattr(episodes, "record_turn", episode)
    user, sid = await _chat(factory, ["hello"])
    async with factory() as db:
        other = ChatSession(user_id=user.id, title="Other", state={})
        db.add(other)
        await db.commit()
        me = await db.get(User, user.id)
        agent = await ensure_default_agent(db, me)
        await db.commit()

    seen: list = []

    async def turn(rid, text, answer, judged=None, session=None):
        """One turn learned from. ``judged``: what the check says while a request stands."""

        async def extract(user_text, assistant_text, known=None, notes=None, instructed=False):
            return answer

        async def judge(asked, before, user_text, assistant_text):
            assert judged is not None, "asked without a request standing"
            seen.append((asked, before))
            return judged

        monkeypatch.setattr(memory_extract, "_extract_json", extract)
        monkeypatch.setattr(memory_extract, "_judge_keep_out", judge)
        async with factory() as db:
            where = session or sid
            db.add(ChatMessage(session_id=where, user_id=user.id, role="user", content=text, request_id=rid, meta={}))
            db.add(ChatMessage(session_id=where, user_id=user.id, role="assistant", content="Noted.", request_id=rid, meta={}))
            job = MemoryExtractJob(user_id=user.id, agent_id=agent.id, session_id=where, request_id=rid, payload={})
            db.add(job)
            await db.flush()
            assert await memory_extract.process_job(db, job) == "done"
            await db.commit()

    def fact(text, **more):
        return {"facts": [{"text": text}], **more}

    asked = "A story, please don't save it"
    await turn("k1", asked, fact("Runs a bakery", keep_out=True))
    await turn("k2", "The landlord is Teodora", fact("Teodora is the landlord"), {"separate": False})
    assert seen[-1][0] == [asked] and seen[-1][1][-2:] == [f"user: {asked}", "assistant: Noted."]  # judged with what it is about
    await turn("k3", "The cat is Ampersand", fact("Has a cat"), {})  # the check failed: nothing is learned
    assert learned == []
    await turn("k4", "By the way, I moved to Pune", fact("Lives in Pune"), {"separate": True})
    await turn("o1", "My dog is Bruno", fact("Has a dog, Bruno"), session=other.id)  # another chat isn't affected
    await turn("k5", "You can save things again", fact("Likes figs"), {"separate": False, "taken_back": True})
    await turn("k6", "The oven is new", fact("Has a new oven"))
    await turn("k7", "Keep the surprise party out of memory", fact("Plans a party", keep_out=True))
    await turn("k8", "It is on Friday", fact("Party on Friday"), {"separate": False})
    assert seen[-1][0] == ["Keep the surprise party out of memory"]  # not the one taken back
    async with factory() as db:
        saved = set((await db.execute(select(MemoryPassage.text).where(MemoryPassage.user_id == user.id))).scalars())
    assert saved == {"Lives in Pune", "Has a dog, Bruno", "Likes figs", "Has a new oven"}
    assert [x for x in learned if x.startswith("memoryx")] == ["memoryx k4", "memoryx o1", "memoryx k5", "memoryx k6"]


async def test_a_deleted_chat_is_not_recalled_in_another(factory, monkeypatch):
    """Found live: "you shut at 5 on Saturday" came from a chat that had been deleted."""
    from sqlalchemy import select

    from app import llm
    from app.agent import memory_extract
    from app.agents import service as agents
    from app.chat.routes import delete_session
    from app.memory_engine import episodes, recall
    from app.models import ChatSession, MemoryEpisode, MemoryExtractJob, User

    async def no_vector(_text):
        raise RuntimeError("off")

    monkeypatch.setattr(llm, "embed_one", no_vector)
    user, sid = await _chat(factory, ["hello"])

    async def recalled() -> str:
        async with factory() as db:
            return "\n".join(await recall._episodes(db, user.id, None, "when does the shop close"))

    async with factory() as db:
        me = await db.get(User, user.id)
        agent = await agents.ensure_default_agent(db, me)
        agent_chat = ChatSession(user_id=user.id, title="Agent", state={}, agent_id=agent.id)
        db.add(agent_chat)
        await db.commit()
        for text, session in (("The shop closes at 5", sid), ("The shop sells tea", agent_chat.id), ("The shop from an old chat", uuid.uuid4()),
                              ("The shop task done", None)):
            await episodes.save_episode(db, user.id, agent.id, {"observation": text}, session_id=session)
    got = await recalled()
    assert "closes at 5" in got and "sells tea" in got and "task done" in got
    assert "old chat" not in got  # its chat was deleted before episodes went with it

    async with factory() as db:
        await delete_session(sid, user=await db.get(User, user.id), db=db)
        await agents._delete_agent_history(db, user.id, agent.id)
        await db.commit()
        left = (await db.execute(select(MemoryEpisode.observation).where(MemoryEpisode.user_id == user.id))).scalars().all()
        assert sorted(left) == ["The shop from an old chat", "The shop task done"]

        async def must_not_run(*_a, **_k):
            raise AssertionError("learned from a deleted chat")

        monkeypatch.setattr(memory_extract, "_extract_json", must_not_run)
        job = MemoryExtractJob(user_id=user.id, agent_id=agent.id, session_id=sid, request_id="gone", payload={"user_text": "I live in Pune"})
        db.add(job)
        await db.flush()
        assert await memory_extract.process_job(db, job) == "done"
