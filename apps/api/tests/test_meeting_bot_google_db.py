"""The bot's own Google sign-in against a real Postgres, with a fake runner: start, Done before signing in, Done after,
the saved sign-in reaching a Meet bot (and not a Zoom one), cancel and forget.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest

from tests.test_meeting_bot_db import FakeRunner, _client
from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


class SigninRunner(FakeRunner):
    def __init__(self):
        super().__init__()
        self.state = {"cookies": [{"name": "NID", "domain": ".google.com"}]}
        self.typed: list[tuple[str, str, bool]] = []

    async def signin_start(self, stream_key):
        return {"handle": "sbx-signin", "control_url": f"https://6080-sbx.e2b.app/vnc.html?password={stream_key}"}

    async def signin_read(self, handle):
        return json.dumps({**self.state, "account": "notetaker.bot@example.com"})

    async def signin_check(self, handle):
        from app.meetings import meetbot

        return meetbot.signed_in(self.state)

    async def signin_type(self, handle, text, enter=False):
        self.typed.append((handle, text, enter))


@pytest.fixture
def runner(monkeypatch, factory):  # noqa: F811
    from app import db as app_db
    from app.meetings import bot

    fake = SigninRunner()
    bot.use_provider(fake)
    monkeypatch.setattr(app_db, "SessionLocal", factory)
    yield fake
    bot.use_provider(None)


async def test_sign_in_is_saved_and_reaches_meet_bots(factory, runner, monkeypatch):  # noqa: F811
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user, monkeypatch) as c:
        assert (await c.post("/api/meetings/bot/google/finish")).status_code == 409  # not started
        r = (await c.post("/api/meetings/bot/google/start")).json()
        assert r["control_url"].startswith("https://6080-") and r["signing_in"]

        r = await c.post("/api/meetings/bot/google/finish")
        assert r.status_code == 409 and "isn't signed in" in r.json()["detail"]  # no SID cookie yet

        runner.state = {"cookies": [{"name": "SID", "domain": ".google.com", "value": "v"},
                                    {"name": "ad", "domain": ".doubleclick.net"}]}  # fmt: skip
        r = (await c.post("/api/meetings/bot/google/finish")).json()
        assert r == {"signed_in": True, "at": r["at"], "signing_in": False, "account": "notetaker.bot@example.com", "needs_signin": False}
        assert "sbx-signin" in runner.stopped
        assert (await c.get("/api/meetings/bot/google")).json()["signed_in"]

        await c.post("/api/meetings/bot", json={"join_url": "https://meet.google.com/abc-defg-hij"})
        await c.post("/api/meetings/bot", json={"join_url": "https://zoom.us/j/81234567890"})
        for _ in range(50):
            if len(runner.started) == 2:
                break
            await asyncio.sleep(0.05)
        meet, zoom = sorted(runner.started, key=lambda s: s.platform)
        assert json.loads(meet.google_state)["cookies"] == [{"name": "SID", "domain": ".google.com", "value": "v"}]
        assert zoom.google_state == ""

        assert not (await c.delete("/api/meetings/bot/google")).json()["signed_in"]


async def test_cancel_removes_the_sign_in_sandbox(factory, runner, monkeypatch):  # noqa: F811
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user, monkeypatch) as c:
        await c.post("/api/meetings/bot/google/start")
        r = (await c.post("/api/meetings/bot/google/cancel")).json()
        assert not r["signing_in"] and "sbx-signin" in runner.stopped


async def test_typing_reaches_the_sign_in_browser_exactly(factory, runner, monkeypatch):  # noqa: F811
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user, monkeypatch) as c:
        assert (await c.post("/api/meetings/bot/google/type", json={"text": "x"})).status_code == 409  # not started
        await c.post("/api/meetings/bot/google/start")
        text = "Ab#9 $%^&*()_+{}|:\"<>?~"
        assert (await c.post("/api/meetings/bot/google/type", json={"text": text, "enter": True})).json() == {"ok": True}
        assert runner.typed == [("sbx-signin", text, True)]
        assert (await c.post("/api/meetings/bot/google/type", json={"text": ""})).status_code == 422
        assert (await c.post("/api/meetings/bot/google/type", json={"text": "a" * 501})).status_code == 422


async def test_an_expired_sign_in_says_to_start_again(factory, runner, monkeypatch):  # noqa: F811
    from app.models import User

    user, _ = await _user_with_agents(factory)
    async with _client(factory, user, monkeypatch) as c:
        await c.post("/api/meetings/bot/google/start")
        async with factory() as db:
            u = await db.get(User, user.id)
            u.meeting_prefs = {**u.meeting_prefs, "bot_signin": {**u.meeting_prefs["bot_signin"], "at": "2020-01-01T00:00:00+00:00"}}
            await db.commit()
        assert not (await c.get("/api/meetings/bot/google")).json()["signing_in"]
        r = await c.post("/api/meetings/bot/google/finish")
        assert r.status_code == 409 and "30 minutes" in r.json()["detail"]
        assert (await c.post("/api/meetings/bot/google/finish")).json()["detail"] == "Start the sign-in first."


async def _signed_in_bot(c, runner):
    runner.state = {"cookies": [{"name": "SID", "domain": ".google.com", "value": "v1"}]}
    await c.post("/api/meetings/bot/google/start")
    g = (await c.post("/api/meetings/bot/google/finish")).json()
    assert g["signed_in"] and g["account"] == "notetaker.bot@example.com" and not g["needs_signin"]
    m = (await c.post("/api/meetings/bot", json={"join_url": "https://meet.google.com/abc-defg-hij"})).json()
    for _ in range(50):
        if runner.started:
            break
        await asyncio.sleep(0.05)
    return m, {"Authorization": f"Bearer {runner.started[-1].token}"}


async def test_fresh_cookies_from_a_bot_keep_the_sign_in_alive(factory, runner, monkeypatch):  # noqa: F811
    from app.models import User
    from app.security import decrypt

    user, _ = await _user_with_agents(factory)
    async with _client(factory, user, monkeypatch) as c:
        m, h = await _signed_in_bot(c, runner)
        fresh = {"cookies": [{"name": "SID", "domain": ".google.com", "value": "v2"}, {"name": "x", "domain": ".evil.test"}]}
        await c.post("/api/meetings/bot/ingest", json={"status": "in_call", "google_state": fresh}, headers=h)
        async with factory() as db:
            u = await db.get(User, user.id)
            saved = json.loads(decrypt(u.meeting_prefs["bot_google"]))
        assert saved["cookies"] == [{"name": "SID", "domain": ".google.com", "value": "v2"}]  # google.com only
        signed_out = {"cookies": [{"name": "NID", "domain": ".google.com"}]}
        await c.post("/api/meetings/bot/ingest", json={"google_state": signed_out}, headers=h)
        async with factory() as db:
            u = await db.get(User, user.id)
            assert json.loads(decrypt(u.meeting_prefs["bot_google"]))["cookies"][0]["value"] == "v2"  # not replaced


async def test_a_signed_out_bot_asks_for_a_new_sign_in_and_nudges_once(factory, runner, monkeypatch):  # noqa: F811
    from sqlalchemy import select

    from app.models import Nudge

    user, _ = await _user_with_agents(factory)
    async with _client(factory, user, monkeypatch) as c:
        m, h = await _signed_in_bot(c, runner)
        r = await c.post("/api/meetings/bot/ingest", json={"status": "needs_signin", "note": "Google signed the bot out"}, headers=h)
        assert r.json() == {"stop": True}
        assert (await c.get(f"/api/meetings/{m['id']}")).json()["bot"]["state"] == "needs_signin"
        g = (await c.get("/api/meetings/bot/google")).json()
        assert g["signed_in"] and g["needs_signin"]
        m2, h2 = await _signed_in_bot(c, runner)  # signing in again clears it
        assert not (await c.get("/api/meetings/bot/google")).json()["needs_signin"]
        await c.post("/api/meetings/bot/ingest", json={"status": "needs_signin"}, headers=h2)
        async with factory() as db:
            rows = (await db.execute(select(Nudge).where(Nudge.user_id == user.id))).scalars().all()
        assert len(rows) == 1 and rows[0].href == "/meetings" and "sign-in" in rows[0].title  # once a day


async def test_the_page_saves_the_sign_in_by_itself_once_google_accepts_it(factory, runner, monkeypatch):  # noqa: F811
    user, _ = await _user_with_agents(factory)
    async with _client(factory, user, monkeypatch) as c:
        await c.post("/api/meetings/bot/google/start")
        r = (await c.post("/api/meetings/bot/google/finish?auto=true")).json()
        assert r["waiting"] and not r["signed_in"] and r["signing_in"] and "sbx-signin" not in runner.stopped
        runner.state = {"cookies": [{"name": "SID", "domain": ".google.com", "value": "v"}]}
        r = (await c.post("/api/meetings/bot/google/finish?auto=true")).json()
        assert r["signed_in"] and not r.get("waiting") and "sbx-signin" in runner.stopped
