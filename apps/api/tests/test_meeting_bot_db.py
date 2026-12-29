"""Meeting bot routes against a real Postgres, with a fake bot runner (no sandbox): send, ingest, wake question, end and
notes; scheduling; stop; tokens are per meeting.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


class FakeRunner:
    name = "fake"

    def __init__(self):
        self.started, self.stopped = [], []

    async def start(self, spec):
        self.started.append(spec)
        return f"sbx-{len(self.started)}"

    async def stop(self, handle):
        self.stopped.append(handle)


@pytest.fixture
def runner(monkeypatch, factory):  # noqa: F811
    from app import db as app_db
    from app.meetings import bot

    fake = FakeRunner()
    bot.use_provider(fake)
    monkeypatch.setattr(app_db, "SessionLocal", factory)
    yield fake
    bot.use_provider(None)


def _client(factory, user, monkeypatch):  # noqa: F811
    from app.agent import meter
    from app.db import get_db
    from app.deps import current_user
    from app.meetings import routes, service

    async def no(*a, **k):
        return False

    async def fake_complete(system, user_text, **k):
        if "JSON" in system:
            return '{"summary": "Pricing agreed.", "action_items": [{"task": "Send deck", "owner": "Asha"}]}'
        return "It was 4.2 million."

    async def no_recall(*a):
        return ""

    monkeypatch.setattr(routes, "rate_limited", no)
    monkeypatch.setattr(meter, "over_user_cap", no)
    monkeypatch.setattr(meter, "count", lambda *a, **k: None)
    monkeypatch.setattr(service, "_complete", fake_complete)
    monkeypatch.setattr(service, "_recall", no_recall)
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")

    async def db_dep():
        async with factory() as db:
            yield db

    app.dependency_overrides[get_db] = db_dep
    app.dependency_overrides[current_user] = lambda: user
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app.test")


async def _settle():
    from app.meetings import bot

    for _ in range(50):
        if not bot._tasks:
            return
        await asyncio.sleep(0.05)


async def test_bot_joins_listens_answers_and_writes_notes(factory, runner, monkeypatch):  # noqa: F811
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user, monkeypatch) as c:
        body = {"join_url": "https://meet.google.com/abc-defg-hij", "title": "QBR"}
        assert (await c.post("/api/meetings/bot", json={**body, "join_url": "https://x.test/a", "consent": True})).status_code == 400
        m = (await c.post("/api/meetings/bot", json={**body, "consent": True})).json()
        mid = m["id"]
        assert m["source"] == "bot" and m["status"] == "recording" and m["bot"]["state"] == "starting"
        await _settle()
        assert runner.started[0].platform == "meet" and runner.started[0].join_url.endswith("abc-defg-hij")
        token = runner.started[0].token
        got = (await c.get(f"/api/meetings/{mid}")).json()
        assert got["bot"]["state"] == "joining" and "handle" not in got["bot"]

        h = {"Authorization": f"Bearer {token}"}
        assert (await c.post("/api/meetings/bot/ingest", json={"status": "in_call"}, headers={"Authorization": "Bearer nope"})).status_code == 401
        r = await c.post("/api/meetings/bot/ingest", json={"status": "in_call"}, headers=h)
        assert r.json() == {"stop": False}
        lines = [{"speaker": "Asha", "text": "Q3 came in at 4.2 million.", "at": 3},
                 {"speaker": "Ravi", "text": "Lumio, what was Q3 revenue?", "at": 9}]  # fmt: skip
        assert (await c.post("/api/meetings/bot/ingest", json={"lines": lines}, headers=h)).json() == {"stop": False}
        got = (await c.get(f"/api/meetings/{mid}")).json()
        assert [s["text"] for s in got["transcript"]] == ["Asha: Q3 came in at 4.2 million.", "Ravi: Lumio, what was Q3 revenue?"]
        assert got["questions"][0]["a"] == "It was 4.2 million." and got["questions"][0]["spoken"] is True
        assert got["bot"]["state"] == "in_call"

        assert (await c.post("/api/meetings/bot/ingest", json={"status": "ended", "note": "the call ended"}, headers=h)).json() == {"stop": True}
        await _settle()
        got = (await c.get(f"/api/meetings/{mid}")).json()
        assert got["status"] == "done" and got["notes"]["summary"] == "Pricing agreed."
        assert got["bot"]["state"] == "ended" and runner.stopped == ["sbx-1"]
        # A late post after the end tells the bot to leave and changes nothing.
        assert (await c.post("/api/meetings/bot/ingest", json={"lines": [{"text": "late"}]}, headers=h)).json() == {"stop": True}


async def test_later_meeting_is_scheduled_then_started_and_can_be_stopped(factory, runner, monkeypatch):  # noqa: F811
    from app.meetings import bot

    user, _ = await _user_with_agents(factory)
    async with _client(factory, user, monkeypatch) as c:
        soon = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
        m = (await c.post("/api/meetings/bot", json={"join_url": "https://teams.live.com/meet/9381234567890", "consent": True, "at": soon})).json()
        assert m["bot"]["state"] == "scheduled" and m["status"] == "planned" and not runner.started
        assert await bot.scheduler_tick() == 0  # not due yet
        async with factory() as db:
            from app.models import Meeting

            row = await db.get(Meeting, __import__("uuid").UUID(m["id"]))
            row.bot = {**row.bot, "at": datetime.now(timezone.utc).isoformat()}
            await db.commit()
        assert await bot.scheduler_tick() == 1
        await _settle()
        assert runner.started[0].platform == "teams"
        stopped = (await c.post(f"/api/meetings/{m['id']}/bot/stop")).json()
        assert stopped["bot"]["state"] == "stopped"
        await _settle()
        assert runner.stopped == ["sbx-1"]
        # The bot's next post is told to leave.
        h = {"Authorization": f"Bearer {runner.started[0].token}"}
        assert (await c.post("/api/meetings/bot/ingest", json={"status": "in_call"}, headers=h)).json() == {"stop": True}
        assert (await c.post(f"/api/meetings/{m['id']}/bot/stop")).status_code == 409


async def test_a_token_only_reaches_its_own_meeting(factory, runner, monkeypatch):  # noqa: F811
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user, monkeypatch) as c:
        a = (await c.post("/api/meetings/bot", json={"join_url": "https://zoom.us/j/81234567890", "consent": True})).json()
        b = (await c.post("/api/meetings/bot", json={"join_url": "https://zoom.us/j/81234567891", "consent": True})).json()
        await _settle()
        assert (await c.post("/api/meetings/bot", json={"join_url": "https://zoom.us/j/81234567892", "consent": True})).status_code == 409
        tok_a = next(s.token for s in runner.started if s.meeting_id == a["id"])
        await c.post("/api/meetings/bot/ingest", json={"lines": [{"text": "only in A"}]}, headers={"Authorization": f"Bearer {tok_a}"})
        assert (await c.get(f"/api/meetings/{b['id']}")).json()["transcript"] == []
        assert len((await c.get(f"/api/meetings/{a['id']}")).json()["transcript"]) == 1


async def test_meetings_that_are_over_stop_looking_live(factory, runner, monkeypatch):  # noqa: F811
    from sqlalchemy import update

    from app.meetings import bot
    from app.models import Meeting

    user, _ = await _user_with_agents(factory)
    async with _client(factory, user, monkeypatch) as c:
        old = datetime.now(timezone.utc) - timedelta(days=6)
        said = [{"seq": 0, "at": 1, "text": "hello"}]
        async with factory() as db:
            stuck = Meeting(user_id=user.id, status="recording", source="bot", started_at=old, bot={"state": "joining", "platform": "teams", "started_at": old.isoformat(), "handle": "sbx-old"})
            tab = Meeting(user_id=user.id, status="recording", source="tab", started_at=old, transcript=said, bot={})
            fresh = Meeting(user_id=user.id, status="recording", source="mic", started_at=old, bot={})
            db.add_all([stuck, tab, fresh])
            await db.commit()
            ids = [str(x.id) for x in (stuck, tab, fresh)]
            await db.execute(update(Meeting).where(Meeting.id.in_([stuck.id, tab.id])).values(updated_at=old))
            await db.commit()
        await bot.close_finished()
        await _settle()
        stops = list(runner.stopped)
        await bot.close_finished()  # once is enough
        await _settle()
        assert runner.stopped == stops
        a, b, live = [(await c.get(f"/api/meetings/{i}")).json() for i in ids]
        assert a["status"] == "done" and a["bot"]["state"] == "failed" and "sbx-old" in stops
        assert b["status"] == "done" and b["notes"]["summary"] and b["bot"] is None and b["ended_at"][:10] == old.isoformat()[:10]
        assert live["status"] == "recording"
