"""What an admin sees of one person (docs/ADMIN.md "One person"), against Postgres: their own agents, use and runs, no
written text, inputs or secrets, and an audit row for the look."""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

pytestmark = pytest.mark.skipif(not os.environ.get("CHECKME_TEST_DATABASE_URL", ""), reason="CHECKME_TEST_DATABASE_URL not set")
NOW = datetime.now(timezone.utc)


def _meta(**extra):
    return {
        "usage": {"input": 900, "cached": 700, "output": 100, "cost_usd": 0.02, "models": []},
        "performance": {"db_wait_ms": 1, "model_ms": 2000, "elapsed": 3000, "model_calls": 2, "calls": 1, "connector": 400, "cached": 0},
        "timing": {"reply_ms": 3000, "llm_ms": 2000, "llm_calls": 2, "tools": [{"tool": "call_tool", "ms": 400}, {"tool": "web_search", "ms": 90}],
                   "calls": [{"connector": "school", "tool": "timetable", "ms": 400, "action": "PRIVATE-ACTION"}]},
        "tool_digest": [{"tool": "call_tool", "args": {"to": "PRIVATE-ARG"}, "status": "error", "facts": {"error": "Refused key sk-abcdefghijklmnop1234", "name": "PRIVATE-FACT"}},
                        {"tool": "web_search", "args": {"q": "PRIVATE-ARG"}, "status": "ran", "facts": {"result": "PRIVATE-FACT"}}],
        **extra,
    }  # fmt: skip


@pytest.mark.asyncio
async def test_an_admin_sees_what_ran_but_not_what_was_said(factory, monkeypatch):  # noqa: F811
    from app.admin import routes
    from app.config import get_settings
    from app.db import get_db
    from app.deps import current_user
    from app.models import AgentJob, AuditEvent, ChatMessage, ChatSession, JobTraceStep, ModelKey, UsageDaily

    person, agents = await _user_with_agents(factory, "Tutor", "Helper")
    other, others = await _user_with_agents(factory, "Tutor", "Helper")
    async with factory() as db:
        for u, a in ((person, agents[0]), (other, others[0])):
            chat = ChatSession(user_id=u.id, agent_id=a.id, title="PRIVATE-TITLE")
            db.add(chat)
            await db.flush()
            db.add(ChatMessage(session_id=chat.id, user_id=u.id, role="user", content="PRIVATE-QUESTION"))
            db.add(ChatMessage(session_id=chat.id, user_id=u.id, role="assistant", content="PRIVATE-ANSWER", meta=_meta(), created_at=NOW - timedelta(minutes=2)))
            db.add(ChatMessage(session_id=chat.id, user_id=u.id, role="assistant", content="PRIVATE-ANSWER", meta={"failed": True}, created_at=NOW - timedelta(minutes=1)))
            job = AgentJob(user_id=u.id, agent_id=a.id, title="PRIVATE-TITLE", prompt="PRIVATE-PROMPT", status="failed", error="It broke", created_at=NOW - timedelta(minutes=3))
            db.add(job)
            await db.flush()
            db.add(JobTraceStep(job_id=job.id, user_id=u.id, tool="read_file", why="PRIVATE-WHY", args={"path": "PRIVATE-ARG"}, result="PRIVATE-RESULT", ms=12))
            db.add(UsageDaily(user_id=u.id, day=date.today(), feature="chat", model="m", calls=2, input_tokens=900, cached_tokens=700, output_tokens=100))
            db.add(ModelKey(user_id=u.id, provider="openai", key_enc="PRIVATE-KEY", hint="9z9z", status="ok"))
        await db.commit()
    who = {"user": other}
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")

    async def session():
        async with factory() as s:
            yield s

    app.dependency_overrides[get_db] = session
    app.dependency_overrides[current_user] = lambda: who["user"]
    base = f"/api/admin/users/{person.id}"
    monkeypatch.setattr(get_settings(), "admin_emails", "")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        for path in (base, f"{base}/activity", f"{base}/jobs/{job.id}"):
            assert (await c.get(path)).status_code == 404  # not an admin
        monkeypatch.setattr(get_settings(), "admin_emails", other.email)
        seen = (await c.get(base)).json()
        await c.get(base)
        feed = (await c.get(f"{base}/activity")).json()
        bad = (await c.get(f"{base}/activity?problems=true")).json()["items"]
        [mine] = [i for i in feed["items"] if i["type"] == "job"]
        steps = (await c.get(f"{base}/jobs/{mine['id']}")).json()["steps"]
        assert (await c.get(f"{base}/jobs/{job.id}")).json()["steps"] == []  # another person's job
        only = (await c.get(f"{base}/activity?agent={agents[1].id}")).json()["items"]
        early = (await c.get(f"{base}/activity", params={"before": feed["items"][1]["at"]})).json()["items"]
    text = json.dumps([seen, feed, bad, steps])
    assert "PRIVATE" not in text and "sk-abc" not in text and "9z9z" not in text
    row = next(a for a in seen["agents"] if a["id"] == str(agents[0].id))
    assert (row["replies"], row["failed"], row["tokens"], row["cost_usd"], row["jobs"]) == (2, 1, 1000, 0.02, 1)
    assert seen["by_day"][0]["cached"] == 700 and seen["model_keys"] == [{"provider": "OpenAI", "status": "ok"}]
    assert [(i["type"], i["status"]) for i in feed["items"]] == [("reply", "failed"), ("reply", "done"), ("job", "failed")]
    reply = feed["items"][1]
    assert [(t["tool"], t["ms"], t["status"]) for t in reply["tools"]] == [("call_tool", 400, "error"), ("web_search", 90, "ran")]
    assert reply["performance"]["model_calls"] == 2 and reply["calls"] == [{"connector": "school", "tool": "timetable", "ms": 400}]
    assert len(bad) == 2 and only == [] and len(early) == 1 and steps[0]["tool"] == "read_file"
    async with factory() as db:
        rows = (await db.execute(select(AuditEvent).where(AuditEvent.user_id == person.id, AuditEvent.action == "admin_viewed_account"))).scalars().all()
    assert len(rows) == 1 and rows[0].actor_id == other.id  # once an hour, not once a click
