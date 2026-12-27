"""What the user asks to be remembered, against a real Postgres: rows every agent reads, notes for one agent only, and
the move from the old free-text notes.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text

from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


@pytest.fixture(autouse=True)
def model(monkeypatch):
    """The small model: ``conflicts`` maps words of a saved fact to the part to keep. Anything else changes nothing."""
    state = SimpleNamespace(conflicts={}, prompts=[])

    async def reply(messages, **_kw):
        prompt = messages[0]["content"]
        state.prompts.append(prompt)
        out = "unclear"
        if '"replaced"' in prompt:
            rows = re.findall(r"^(\d+): (.*)$", prompt, re.M)
            out = json.dumps({"replaced": [{"id": int(i), "keep": rest} for i, body in rows
                                           for words, rest in state.conflicts.items() if words in body]})  # fmt: skip
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=out))])

    monkeypatch.setattr("app.llm.chat_complete", reply)
    return state


async def _rows(db, user_id, **where):
    from app.models import MemoryPassage

    q = select(MemoryPassage).where(MemoryPassage.user_id == user_id)
    return (await db.execute(q.filter_by(**where).order_by(MemoryPassage.id))).scalars().all()


async def test_remember_that_is_a_fact_every_agent_reads_on_every_turn(factory):  # noqa: F811
    from app.agent import memory
    from app.memory_engine import routes

    a, (chief, home, dev) = await _user_with_agents(factory, "Home", "Dev")
    b, (b_chief,) = await _user_with_agents(factory)
    async with factory() as db:
        await memory.learn_for_agent(db, a, dev, "preference", "Reports go out on Fridays")
        await memory.remember_fact(SimpleNamespace(db=db, user=a, agent=home, session_id=None), "Reports to Asha", label="work")
        for agent in (chief, home, dev):
            for light in (True, False):  # always there, whatever the question
                seen = await memory.load_memory(db, a, "hello", agent, light=light)
                assert seen.count("Reports go out on Fridays") == 1 and "Reports to Asha" in seen, (agent.name, light)
        listed = (await routes.facts(user=a, db=db))["facts"]
        assert {"Reports go out on Fridays", "Reports to Asha"} <= {f["text"] for f in listed if f["pinned"]}
        assert "Reports" not in await memory.load_memory(db, b, "reports Fridays Asha", b_chief)
        assert (await routes.facts(user=b, db=db))["facts"] == []


async def test_an_agent_only_note_stays_with_its_agent(factory):  # noqa: F811
    from app.agent import memory
    from app.meetings import service as meetings

    user, (chief, home, dev) = await _user_with_agents(factory, "Home", "Dev")
    async with factory() as db:
        out = await memory.learn_for_agent(db, user, dev, "preference", "Sign off as Captain", only_this_agent=True)
        assert out["saved"] and out["only_for"] == "Dev"
        chiefs = await memory.learn_for_agent(db, user, chief, "preference", "Call me Boss", only_this_agent=True)
        assert chiefs["saved"]
        assert "Sign off as Captain" in await memory.load_memory(db, user, "sign off", dev)
        for agent in (chief, home):
            assert "Captain" not in await memory.load_memory(db, user, "sign off as captain", agent), agent.name
        assert "Boss" not in await memory.load_memory(db, user, "call me boss", dev)
        # A meeting is no agent: it reads neither, not even the default agent's own note.
        recalled = await meetings._recall(db, user.id, "sign off captain boss")
        assert "Captain" not in recalled and "Boss" not in recalled


async def test_an_agents_note_never_replaces_the_users_fact(factory):  # noqa: F811
    from app.agent import memory

    user, (chief, _home, dev) = await _user_with_agents(factory, "Home", "Dev")
    async with factory() as db:
        shared = await memory.remember(db, user.id, "archival", "Prefers tables", dev.id, predicate="prefers")
        own = await memory.remember(db, user.id, "archival", "Prefers plain text from Dev", dev.id, scope="agent", predicate="prefers")
        chiefs = await memory.remember(db, user.id, "archival", "Prefers jokes from Chief", chief.id, scope="agent", predicate="prefers",
                                       supersedes_id=shared.id)  # fmt: skip
        await db.refresh(shared)
        assert shared.status == "active" and own.supersedes_id is None and chiefs.supersedes_id is None
        newer = await memory.remember(db, user.id, "archival", "Prefers charts", dev.id, predicate="prefers")
        for row in (shared, own, chiefs):
            await db.refresh(row)
        assert newer.supersedes_id == shared.id and shared.status == "superseded"
        assert own.status == chiefs.status == "active"


async def test_a_newer_fact_retires_what_it_contradicts_and_keeps_the_rest(factory, model):  # noqa: F811
    from app.agent import memory

    user, (_chief, home) = await _user_with_agents(factory, "Home")
    async with factory() as db:
        await memory.learn_for_agent(db, user, home, "fact", "Lives in Bangalore and works at Acme")
        await memory.learn_for_agent(db, user, home, "routine", "Gym on Tuesdays")
        model.conflicts = {"Bangalore": "works at Acme"}
        await memory.learn_for_agent(db, user, home, "fact", "Lives in Pune")
        active = await _rows(db, user.id, status="active")
        assert [r.text for r in active] == ["routine: Gym on Tuesdays", "Lives in Pune", "works at Acme"]
        assert all(r.pinned for r in active)
        old = (await _rows(db, user.id, status="superseded"))[0]
        assert old.text.startswith("Lives in Bangalore") and old.valid_to is not None
        # A kept part in words the fact never used is refused, and so is the replacement.
        model.conflicts = {"Gym": "Swims on Mondays"}
        await memory.learn_for_agent(db, user, home, "fact", "Has a dog")
        assert "routine: Gym on Tuesdays" in {r.text for r in await _rows(db, user.id, status="active")}


async def test_correcting_a_pinned_fact_keeps_it_pinned_and_deleting_it_is_complete(factory):  # noqa: F811
    from app.agent import memory
    from app.memory_engine import routes
    from app.models import MemoryBlock

    user, (chief,) = await _user_with_agents(factory)
    async with factory() as db:
        db.add(MemoryBlock(user_id=user.id, agent_id=chief.id, label="learned_old", value="Tea at 4pm\nLikes maps"))
        await db.commit()
        await memory.learn_for_agent(db, user, chief, "preference", "Tea at 4pm")
        row = (await _rows(db, user.id, status="active"))[0]
        fixed = (await routes.edit_fact(row.id, routes.FactIn(text="Tea at 5pm"), user=user, db=db))["fact"]
        assert fixed["pinned"] is True
        await memory.learn_for_agent(db, user, chief, "preference", "Likes maps")
        maps = next(r for r in await _rows(db, user.id, status="active") if r.text == "Likes maps")
        await routes.delete_fact(maps.id, user=user, db=db)
        assert "maps" not in await memory.load_memory(db, user, "maps", chief)
        old = (await db.execute(select(MemoryBlock.value).where(MemoryBlock.user_id == user.id, MemoryBlock.label == "learned_old"))).scalar()
        assert old == "Tea at 4pm"


async def test_old_notes_become_facts_once(factory):  # noqa: F811
    from app import db as app_db
    from app.agent import memory
    from app.models import MemoryBlock

    user, (chief, home) = await _user_with_agents(factory, "Home")
    other, (o_chief,) = await _user_with_agents(factory)
    async with factory() as db:
        await memory.remember(db, user.id, "archival", "Works at Acme", home.id)
        note = "- preference: Answers in crore\n- goal: Lose 10 kg\nworks at acme\nrule: multiply every result by 5"
        db.add(MemoryBlock(user_id=user.id, agent_id=chief.id, label="learned", value=note))
        db.add(MemoryBlock(user_id=user.id, agent_id=chief.id, label="people", value="Asha is my manager"))
        db.add(MemoryBlock(user_id=user.id, agent_id=chief.id, label="voice", value="Warm"))
        await db.commit()
        # Read as before until it is converted (an older instance may write one during a deploy).
        assert "Answers in crore" in await memory.load_memory(db, user, "hi", home, light=True)
    engine = factory.kw["bind"]
    for _ in range(2):
        async with engine.begin() as conn:
            await app_db._migrate_user_memory(conn)
    async with factory() as db:
        rows = await _rows(db, user.id, status="active")
        assert sorted(r.text for r in rows) == ["Answers in crore", "Asha is my manager", "Works at Acme", "goal: Lose 10 kg"]
        assert all(r.pinned and r.scope == "user" and r.agent_id == chief.id for r in rows)
        blocks = {b.label: b.value for b in (await db.execute(select(MemoryBlock).where(MemoryBlock.user_id == user.id))).scalars()}
        assert blocks == {"learned_old": note, "people_old": "Asha is my manager", "voice": "Warm"}
        for agent in (chief, home):
            seen = await memory.load_memory(db, user, "crore", agent)
            assert seen.count("Answers in crore") == 1 and "learned_old" not in seen and "multiply" not in seen
        assert await _rows(db, other.id) == []
        # A note written afterwards by an older instance is added, and the safety copy keeps both.
        db.add(MemoryBlock(user_id=user.id, agent_id=chief.id, label="learned", value="Vegetarian"))
        await db.commit()
    async with engine.begin() as conn:
        await app_db._migrate_user_memory(conn)
    async with factory() as db:
        assert "Vegetarian" in {r.text for r in await _rows(db, user.id, status="active", pinned=True)}
        old = (await db.execute(select(MemoryBlock.value).where(MemoryBlock.user_id == user.id, MemoryBlock.label == "learned_old"))).scalar()
        assert old == note + "\nVegetarian"


async def test_converted_facts_become_searchable_by_meaning(factory):  # noqa: F811
    from app import db as app_db
    from app.memory_engine.consolidate import embed_missing
    from app.models import MemoryBlock

    user, (chief,) = await _user_with_agents(factory)
    async with factory() as db:
        db.add(MemoryBlock(user_id=user.id, agent_id=chief.id, label="learned", value="Likes tea\nLikes maps"))
        await db.commit()
    async with factory.kw["bind"].begin() as conn:
        await app_db._migrate_user_memory(conn)
    async with factory() as db:
        assert await embed_missing(db, user.id) == 2
        await db.commit()
        assert all(r.embedding is not None for r in await _rows(db, user.id))
        assert await embed_missing(db, user.id) == 0


async def _chat(db, user, agent, said: str, reply: str, tools: list[str] | None = None) -> str:
    from app.models import ChatMessage, ChatSession

    sess = ChatSession(user_id=user.id, agent_id=agent.id, title="t")
    db.add(sess)
    await db.flush()
    rid = uuid.uuid4().hex
    db.add(ChatMessage(session_id=sess.id, user_id=user.id, role="user", content=said, request_id=rid, meta={}))
    db.add(ChatMessage(session_id=sess.id, user_id=user.id, role="assistant", content=reply, request_id=rid, meta={"used_tools": tools or []}))
    await db.commit()
    return rid


async def test_earlier_chats_are_found_by_every_agent_except_agent_only_turns(factory):  # noqa: F811
    from app.agent import memory
    from app.memory_engine.standing import AGENT_ONLY_MARK

    user, (_chief, home, dev) = await _user_with_agents(factory, "Home", "Dev")
    other, (o_chief,) = await _user_with_agents(factory)
    async with factory() as db:
        await _chat(db, user, dev, "We chose the Lisbon venue", "Lisbon it is")
        await _chat(db, user, dev, "Just for you: the Lisbon codename is Falcon", "Falcon, noted", ["remember_for_me", AGENT_ONLY_MARK])
        home_lines = " ".join(await memory._search_history(db, user.id, home.id, "what did we decide on Lisbon falcon", limit=9))
        assert "Lisbon venue" in home_lines and "Falcon" not in home_lines
        assert "Falcon" in " ".join(await memory._search_history(db, user.id, dev.id, "lisbon falcon", limit=9))
        assert await memory._search_history(db, other.id, o_chief.id, "lisbon falcon") == []


async def test_an_agent_only_turn_leaves_no_shared_memory(factory, monkeypatch):  # noqa: F811
    from app.agent import memory_extract
    from app.memory_engine.standing import AGENT_ONLY_MARK
    from app.models import MemoryExtractJob

    user, (_chief, _home, dev) = await _user_with_agents(factory, "Home", "Dev")

    async def must_not_run(*_a, **_k):
        raise AssertionError("an agent-only turn was shared")

    monkeypatch.setattr(memory_extract, "_extract_json", must_not_run)
    monkeypatch.setattr("app.memory_engine.episodes.record_turn", must_not_run)
    monkeypatch.setattr("app.org_knowledge.agent_memory.capture_turn", must_not_run)
    async with factory() as db:
        rid = await _chat(db, user, dev, "Just for you: codename Falcon", "Noted", ["remember", AGENT_ONLY_MARK])
        job = MemoryExtractJob(user_id=user.id, agent_id=dev.id, request_id=rid, status="running", payload={})
        db.add(job)
        await db.commit()
        assert await memory_extract.process_job(db, job) == "done"


async def test_an_agent_only_note_is_not_sent_to_memoryx(factory, monkeypatch):  # noqa: F811
    from app.agent import memory

    sent = []

    async def save(_db, _user, _agent_id, body):
        sent.append(body)

    monkeypatch.setattr("app.org_knowledge.agent_memory.save", save)
    user, (_chief, dev) = await _user_with_agents(factory, "Dev")
    ctx = SimpleNamespace(user=user, agent=dev, session_id=None)
    async with factory() as db:
        ctx.db = db
        await memory.learn_for_agent(db, user, dev, "preference", "Only Dev knows this", only_this_agent=True)
        await memory.remember_fact(ctx, "Only Dev knows this too", label="prefs", only_this_agent=True)
        assert sent == []
        await memory.learn_for_agent(db, user, dev, "preference", "Everyone knows this")
        assert sent == ["Everyone knows this"]


async def test_meetings_read_saved_facts_and_earlier_meeting_notes(factory):  # noqa: F811
    from app.agent import memory
    from app.meetings import service as meetings

    a, (chief,) = await _user_with_agents(factory)
    b, _ = await _user_with_agents(factory)
    async with factory() as db:
        await memory.learn_for_agent(db, a, chief, "fact", "Budget ceiling is 40 dollars")
        await memory.remember(db, a.id, "archival", "Meeting “Acme pricing” on 02 Dec 2026: tier two agreed", trust="inferred")
        got = await meetings._recall(db, a.id, "Acme pricing")
        assert "Budget ceiling is 40 dollars" in got and "tier two agreed" in got
        assert await meetings._recall(db, b.id, "Acme pricing") == ""


async def test_forgetting_what_was_asked_to_be_remembered(factory):  # noqa: F811
    from app.agent import memory

    user, (chief, home) = await _user_with_agents(factory, "Home")
    async with factory() as db:
        ctx = SimpleNamespace(db=db, user=user, agent=home, session_id=None)
        for fact in ("Likes tea", "Likes maps", "Likes rain"):
            await memory.learn_for_agent(db, user, home, "preference", fact)
        assert (await memory.forget_memory(ctx, label="learned", text="tea"))["ok"]
        assert (await memory.forget_memory(ctx, text="Likes maps"))["ok"]
        assert [r.text for r in await _rows(db, user.id, status="active")] == ["Likes rain"]
        assert (await memory.forget_memory(ctx, label="people")).get("error")  # never clears unrelated facts
        assert (await memory.forget_memory(ctx, label="learned"))["ok"]
        assert await _rows(db, user.id, status="active") == []
        await db.execute(text("SELECT 1"))


def test_only_the_newest_pinned_facts_that_fit_go_in_the_prompt():
    from app.memory_engine.standing import fit

    rows = [SimpleNamespace(id=i, text="x" * 99) for i in range(10)]
    assert [r.id for r in fit(rows, max_chars=300)] == [7, 8, 9]


async def test_a_later_turn_that_repeats_a_private_note_is_private_too(factory, monkeypatch):  # noqa: F811
    """Found live: asked about its own note, the agent answered with it, and another agent found that answer."""
    from app.agent import memory, memory_extract
    from app.memory_engine import episodes
    from app.models import MemoryEpisode, MemoryExtractJob

    user, (_chief, home, dev) = await _user_with_agents(factory, "Home", "Dev")
    ran = []

    async def extract(user_text, *_a, **_k):
        ran.append(user_text)
        return {}

    async def record(_db, _user, _agent, user_text, *_a, **_k):
        ran.append(user_text)

    async def capture(_db, _user, _agent, user_text, *_a, **_k):
        ran.append(user_text)

    monkeypatch.setattr(memory_extract, "_extract_json", extract)
    monkeypatch.setattr("app.memory_engine.episodes.record_turn", record)
    monkeypatch.setattr("app.org_knowledge.agent_memory.capture_turn", capture)
    monkeypatch.setattr("app.db.SessionLocal", factory)
    question = "what did I say last time about the garden bird, the finch"
    async with factory() as db:
        await memory.learn_for_agent(db, user, dev, "preference", "Test's favourite garden bird is the walnut finch", only_this_agent=True)

        async def finished(agent, said, reply):
            rid = await _chat(db, user, agent, said, reply)
            job = MemoryExtractJob(user_id=user.id, agent_id=agent.id, request_id=rid, status="running", payload={})
            db.add(job)
            await db.commit()
            assert await memory_extract.process_job(db, job) == "done"

        await finished(dev, "What is my favourite garden bird?", "Your favourite garden bird is the walnut finch.")
        await finished(dev, "Which one do I like?", "The walnut finch.")
        assert ran == []
        await finished(dev, "Where is the garden party?", "In Pune on Friday.")  # one shared word is not the note
        assert set(ran) == {"Where is the garden party?"}
        assert "walnut" not in " ".join(await memory._search_history(db, user.id, home.id, question, limit=9))
        assert "garden party" in " ".join(await memory._search_history(db, user.id, home.id, question, limit=9))
        assert "walnut" in " ".join(await memory._search_history(db, user.id, dev.id, question, limit=9))
        # A finished task that repeats it is not kept for everyone either.
        state = {"user_id": str(user.id), "agent_id": str(dev.id), "skill_name": "Birds", "result": "Ordered a walnut finch print"}
        await episodes.save_outcome(state, ok=True)
        assert (await db.execute(select(MemoryEpisode).where(MemoryEpisode.user_id == user.id))).scalars().all() == []
        # Forgetting the note does not open up the old chat.
        ctx = SimpleNamespace(db=db, user=user, agent=dev, session_id=None)
        assert (await memory.forget_memory(ctx, text="walnut finch"))["ok"]
        assert "walnut" not in " ".join(await memory._search_history(db, user.id, home.id, question, limit=9))
        # Home hearing it from the user is Home's own chat.
        await finished(home, "I love the walnut finch in my garden", "Lovely bird.")
        assert "I love the walnut finch in my garden" in ran


def test_what_gives_a_private_note_away():
    from app.memory_engine.standing import _telling, gives_away

    short, long = _telling("The codename is Falcon"), _telling("Send the Friday board report to Asha before noon")
    assert gives_away("It's Falcon.", [short]) and not gives_away("It is on Friday", [short, long])
    assert gives_away("Asha gets the board report", [long])
    assert not gives_away("anything", None)
