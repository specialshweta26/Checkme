"""The What I know page's sections, levels, notes on style, download and reset, against a real Postgres."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import func, select

from tests.test_memory_routes_db import _client, _seed
from tests.test_memoryx_sync_db import setup  # noqa: F401
from tests.test_standing_memory_db import _chat
from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


async def _meeting(factory, user):
    from app.agent import memory
    from app.models import Meeting

    async with factory() as db:
        note = await memory.remember(db, user.id, "archival", "Meeting “Roadmap”: ship in March", trust="inferred")
        m = Meeting(user_id=user.id, title="Roadmap", notes={"memory_id": str(note.id)})
        db.add(m)
        await db.commit()
        return note.id, m.id


async def _texts(http, section=""):
    return {f["text"] for f in (await http.get(f"/api/memory/facts?section={section}")).json()["facts"]}


async def _reads(factory, user, agent, query):
    from app.agent import memory

    async with factory() as db:
        return await memory.load_memory(db, user, query, agent=agent)


async def test_sections_show_where_each_memory_came_from(factory):  # noqa: F811
    from app.agent import memory
    from app.models import ChatSession

    ann, (_chief, home, dev) = await _user_with_agents(factory, "Home", "Dev")
    await _meeting(factory, ann)
    async with factory() as db:
        chat = ChatSession(user_id=ann.id, agent_id=home.id)
        db.add(chat)
        await db.flush()
        await memory.learn_for_agent(db, ann, home, "fact", "Based in Bangalore", session_id=chat.id)
        await memory.learn_for_agent(db, ann, dev, "preference", "Answer in haiku", only_this_agent=True)
    async with _client(factory, ann) as http:
        about = (await http.get("/api/memory/facts?section=about")).json()
        assert [(f["text"], f["chat"]["name"], f["agent"]) for f in about["facts"]] == [("Based in Bangalore", "Home", None)]
        assert about["total"] == 1 and {"Home", "Dev"} <= {a["name"] for a in about["agents"]}
        assert await _texts(http, "meetings") == {"Meeting “Roadmap”: ship in March"}
        own = (await http.get("/api/memory/facts?section=agent")).json()["facts"]
        assert [(f["text"], f["agent"]["name"]) for f in own] == [("Answer in haiku", "Dev")]
        assert await _texts(http) == {"Based in Bangalore", "Meeting “Roadmap”: ship in March"}


async def test_a_note_moves_between_the_levels(factory):  # noqa: F811
    from app.agent import memory

    ann, (_chief, home, dev) = await _user_with_agents(factory, "Home", "Dev")
    ben, (_b, ben_home) = await _user_with_agents(factory, "Home")
    async with factory() as db:
        fact = await memory.remember(db, ann.id, "archival", "Codename is Falcon", home.id)
        other = await memory.remember(db, ben.id, "archival", "Codename is Osprey", ben_home.id)
    async with _client(factory, ann) as http:
        assert (await http.post(f"/api/memory/facts/{other.id}/level", json={"agent_id": str(dev.id)})).status_code == 404
        assert (await http.post(f"/api/memory/facts/{fact.id}/level", json={"agent_id": str(ben_home.id)})).status_code == 404
        new = (await http.post(f"/api/memory/facts/{fact.id}/level", json={"agent_id": str(dev.id)})).json()["id"]
        assert await _texts(http, "about") == set() and await _texts(http, "agent") == {"Codename is Falcon"}
        assert "Falcon" in await _reads(factory, ann, dev, "codename")
        assert "Falcon" not in await _reads(factory, ann, home, "codename")
        changes = (await http.get("/api/memory/changes")).json()["changes"]
        assert [c["label"] for c in changes] == ["Moved", "Learned"]
        # Correcting it keeps it private.
        assert (await http.patch(f"/api/memory/facts/{new}", json={"text": "Codename is Heron"})).status_code == 200
        assert "Heron" not in await _reads(factory, ann, home, "codename")
        mine = (await http.get("/api/memory/facts?section=agent")).json()["facts"]
        assert [(f["text"], f["agent"]["name"]) for f in mine] == [("Codename is Heron", "Dev")]
        await http.post(f"/api/memory/facts/{mine[0]['id']}/level", json={"agent_id": None})
        assert await _texts(http, "agent") == set() and "Heron" in await _reads(factory, ann, home, "codename")


async def test_a_private_note_about_a_person_stays_out_of_their_card(factory, monkeypatch):  # noqa: F811
    from app.memory_engine import consolidate
    from app.models import MemoryEntity

    prompts = []

    async def llm(prompt, _limit):
        prompts.append(prompt)
        return "A card."

    monkeypatch.setattr(consolidate, "_llm", llm)
    ann, (chief, dev) = await _user_with_agents(factory, "Dev")
    person, fact, _own = await _seed(factory, ann, chief)
    async with _client(factory, ann) as http:
        assert (await http.post(f"/api/memory/facts/{fact}/level", json={"agent_id": str(dev.id)})).status_code == 200
    async with factory() as db:
        assert (await db.get(MemoryEntity, person)).summary == "" and prompts == []
        assert await consolidate.rewrite_cards(db, ann.id, only={person}) == 0


async def test_meeting_notes_stay_shared_and_a_correction_is_followed(factory):  # noqa: F811
    from app.models import Meeting

    ann, (chief,) = await _user_with_agents(factory)
    note, meeting = await _meeting(factory, ann)
    async with _client(factory, ann) as http:
        assert (await http.post(f"/api/memory/facts/{note}/level", json={"agent_id": str(chief.id)})).status_code == 409
        new = (await http.patch(f"/api/memory/facts/{note}", json={"text": "Meeting “Roadmap”: ship in April"})).json()["fact"]["id"]
        assert await _texts(http, "meetings") == {"Meeting “Roadmap”: ship in April"}
    async with factory() as db:
        assert (await db.get(Meeting, meeting)).notes["memory_id"] == str(new)


async def test_notes_on_answers_are_edited_and_undone(factory):  # noqa: F811
    ann, (_chief, home) = await _user_with_agents(factory, "Home")
    ben, _ = await _user_with_agents(factory)

    async def prefs(http):
        return next(n["text"] for n in (await http.get("/api/memory/style")).json()["notes"] if n["label"] == "prefs")

    async with _client(factory, ann) as http, _client(factory, ben) as other:
        assert (await http.put("/api/memory/style/prefs", json={"text": "Short answers\n\n  Bullets "})).status_code == 200
        assert await prefs(http) == "Short answers\nBullets" and await prefs(other) == ""
        assert "Short answers" in await _reads(factory, ann, home, "hello")
        assert (await http.put("/api/memory/style/prefs", json={"text": "my password is hunter2"})).status_code == 400
        assert (await http.put("/api/memory/style/learned", json={"text": "x"})).status_code == 400
        change = (await http.get("/api/memory/changes")).json()["changes"][0]
        assert change["can_undo"] and (await http.post(f"/api/memory/changes/{change['id']}/undo")).status_code == 200
        assert await prefs(http) == ""


async def test_the_download_has_everything_and_only_the_users_own(factory):  # noqa: F811
    from app.agent import memory
    from app.models import MemoryEpisode

    ann, (chief, dev) = await _user_with_agents(factory, "Dev")
    ben, (ben_chief,) = await _user_with_agents(factory)
    await _seed(factory, ann, chief)
    await _seed(factory, ben, ben_chief, "Rahul Mehta", "rahul@zeta.com")
    await _meeting(factory, ann)
    async with factory() as db:
        await memory.learn_for_agent(db, ann, dev, "preference", "Answer in haiku", only_this_agent=True)
        db.add(MemoryEpisode(user_id=ann.id, agent_id=dev.id, observation="Asked for the March report", result="Sent"))
        await db.commit()
    async with _client(factory, ann) as http:
        await http.put("/api/memory/style/prefs", json={"text": "Short answers"})
        r = await http.get("/api/memory/download")
    assert "attachment" in r.headers["content-disposition"]
    for text in ("User lives in Bangalore", "Priya Nair", "priya@acme.com", "Short answers", "Roadmap", "### Dev", "Answer in haiku", "March report"):
        assert text in r.text, text
    assert "Rahul" not in r.text


async def test_reset_clears_one_users_memory_here_and_in_memoryx(setup, monkeypatch):  # noqa: F811
    from app.agent import memory
    from app.memory_engine import memoryx
    from app.models import ChatMessage, MemoryBlock, MemoryChange, MemoryEntity, MemoryPassage, User

    s = setup
    ann, (chief, dev) = await _user_with_agents(s.factory, "Dev")
    ben, (ben_chief,) = await _user_with_agents(s.factory)
    for user, agent in ((ann, chief), (ben, ben_chief)):
        await _seed(s.factory, user, agent)
        await s.link(user)
        async with s.factory() as db:
            rid = await _chat(db, user, agent, "The venue is Lisbon", "Lisbon it is")
            await memoryx.queue_chat(db, user, agent, rid)
            await db.commit()
    async with s.factory() as db:
        await memory.learn_for_agent(db, ann, dev, "preference", "Answer in haiku", only_this_agent=True)
    await s.run()
    assert s.remote.held(ann.id) and s.remote.held(memoryx.agent_identity(ann.id, dev.id)) and len(s.remote.messages) == 4
    kept = s.remote.held(ben.id)
    s.remote.lose_reply = True  # saved there, but Lumio never heard back
    async with s.factory() as db:
        await memory.remember(db, ann.id, "archival", "Zebra crossing at noon", chief.id)
    await s.run(rounds=1)
    s.remote.lose_reply = False
    assert any("Zebra" in m for m in s.remote.held(ann.id))

    async with _client(s.factory, ann) as http:
        assert (await http.post("/api/memory/reset", json={"confirm": "yes"})).status_code == 422
        assert (await http.post("/api/memory/reset", json={"confirm": "RESET"})).status_code == 200
        assert await _texts(http) == set() and (await http.get("/api/memory/people")).json() == {"people": [], "me": []}
    async with s.factory() as db:
        for model in (MemoryEntity, MemoryBlock, MemoryChange):
            assert await db.scalar(select(func.count()).select_from(model).where(model.user_id == ann.id)) == 0
            assert model is MemoryBlock or await db.scalar(select(func.count()).select_from(model).where(model.user_id == ben.id)) > 0
        assert await db.scalar(select(func.count()).select_from(MemoryPassage).where(MemoryPassage.user_id == ann.id, MemoryPassage.status == "active")) == 0
        assert await db.scalar(select(func.count()).select_from(ChatMessage).where(ChatMessage.user_id == ann.id)) == 2  # chats stay
        assert (await db.get(User, ann.id)).memory_reset_at and not (await db.get(User, ben.id)).memory_reset_at
    await s.run()
    assert s.remote.held(ann.id) == [] and s.remote.held(memoryx.agent_identity(ann.id, dev.id)) == []
    assert s.remote.held(ben.id) == kept and len(s.remote.messages) == 2
    async with s.factory() as db:  # and it learns again
        await memory.remember(db, ann.id, "archival", "Now in Pune", chief.id)
    await s.run()
    assert s.remote.held(ann.id) == ["Now in Pune"]


async def test_a_note_made_private_leaves_the_shared_copy_in_memoryx(setup):  # noqa: F811
    from app.agent import memory
    from app.memory_engine import memoryx

    s = setup
    ann, (_chief, home, dev) = await _user_with_agents(s.factory, "Home", "Dev")
    await s.link(ann)
    async with s.factory() as db:
        fact = await memory.remember(db, ann.id, "archival", "Codename is Falcon", home.id)
        rid = await _chat(db, ann, home, "The codename is Falcon", "Noted")
        await memoryx.queue_chat(db, ann, home, rid)
        await db.commit()
    await s.run()
    assert "Codename is Falcon" in s.remote.held(ann.id) and s.remote.messages
    async with _client(s.factory, ann) as http:
        await http.post(f"/api/memory/facts/{fact.id}/level", json={"agent_id": str(dev.id)})
    await s.run()
    assert s.remote.held(ann.id) == [] and s.remote.messages == {}
    assert s.remote.held(memoryx.agent_identity(ann.id, dev.id)) == ["Codename is Falcon"]
