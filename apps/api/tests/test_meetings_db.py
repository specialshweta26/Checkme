"""Meeting routes against a real Postgres: consent is required, clips append in order (a retry replaces), saying
"Lumio, …?" answers once, ending writes notes, and nobody sees another user's meetings.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import os

import httpx
import pytest
from fastapi import FastAPI

from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


def _client(factory, user, monkeypatch, said):
    from app import cache
    from app.agent import meter
    from app.db import get_db
    from app.deps import current_user
    from app.meetings import routes, service
    from app.voice import transcribe

    async def fake_text(data, kind, **k):
        return said.pop(0)

    async def no_limit(*a, **k):
        return False

    async def under_cap(*a, **k):
        return False

    async def fake_complete(system, user_text, **k):
        if "JSON" in system:
            return '{"summary": "Pricing agreed.", "action_items": [{"task": "Send deck", "owner": "Asha"}]}'
        return "It was 4.2 million."

    async def no_recall(*a):
        return ""

    monkeypatch.setattr(transcribe, "transcribe", fake_text)
    monkeypatch.setattr(transcribe, "enabled", lambda: True)
    monkeypatch.setattr(routes, "rate_limited", no_limit)
    monkeypatch.setattr(meter, "over_user_cap", under_cap)
    monkeypatch.setattr(meter, "count", lambda *a, **k: None)
    monkeypatch.setattr(service, "_complete", fake_complete)
    monkeypatch.setattr(service, "_recall", no_recall)
    assert cache  # imported for symmetry with other route tests
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")

    async def db_dep():
        async with factory() as db:
            yield db

    app.dependency_overrides[get_db] = db_dep
    app.dependency_overrides[current_user] = lambda: user
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app.test")


def _clip(seq, at):
    return {"files": {"audio": ("c.webm", b"x" * 2000, "audio/webm")}, "data": {"seq": str(seq), "at": str(at), "seconds": "20"}}


async def test_a_meeting_from_start_to_notes(factory, monkeypatch):
    user, _ = await _user_with_agents(factory)
    said = ["Q3 came in at 4.2 million.", "Lumio, what was Q3 revenue?", "Second clip again.", "Next steps: Asha sends the deck."]
    async with _client(factory, user, monkeypatch, said) as c:
        r = await c.post("/api/meetings", json={"title": "QBR", "source": "tab"})
        assert r.status_code == 400  # no consent
        m = (await c.post("/api/meetings", json={"title": "QBR", "source": "tab", "consent": True})).json()
        mid = m["id"]
        assert m["status"] == "recording" and m["source"] == "tab"

        assert (await c.post(f"/api/meetings/{mid}/audio", **_clip(0, 0))).json()["segment"]["text"].startswith("Q3")
        out = (await c.post(f"/api/meetings/{mid}/audio", **_clip(1, 20))).json()
        assert out["asked"]["q"] == "what was Q3 revenue?" and out["asked"]["a"] == "It was 4.2 million."
        out = (await c.post(f"/api/meetings/{mid}/audio", **_clip(1, 20))).json()  # the same clip, retried
        assert out["asked"] is None
        await c.post(f"/api/meetings/{mid}/audio", **_clip(3, 60))

        full = (await c.get(f"/api/meetings/{mid}")).json()
        assert [s["seq"] for s in full["transcript"]] == [0, 1, 3]
        assert full["transcript"][1]["text"] == "Second clip again."
        assert full["seconds"] == 80

        typed = (await c.post(f"/api/meetings/{mid}/ask", json={"question": "Who sends the deck?"})).json()
        assert typed["spoken"] is False

        done = (await c.post(f"/api/meetings/{mid}/end")).json()
        assert done["status"] == "done" and done["notes"]["summary"] == "Pricing agreed."
        assert done["notes"]["action_items"][0]["owner"] == "Asha"
        assert len(done["questions"]) == 2
        assert (await c.post(f"/api/meetings/{mid}/audio", **_clip(4, 80))).status_code == 409

        listed = (await c.get("/api/meetings")).json()["meetings"]
        assert listed[0]["id"] == mid and listed[0]["has_notes"] and "transcript" not in listed[0]

    other, _ = await _user_with_agents(factory)
    async with _client(factory, other, monkeypatch, []) as c:
        assert (await c.get(f"/api/meetings/{mid}")).status_code == 404
        assert (await c.delete(f"/api/meetings/{mid}")).status_code == 404
        assert (await c.get("/api/meetings")).json()["meetings"] == []
