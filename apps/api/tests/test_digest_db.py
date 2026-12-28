"""The Daily Digest against a real Postgres (docs/DIGEST.md): to-dos, finished workflows, what runs next, ticking off only
your own items, and one morning and one evening update a day.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

from app.today.board import assemble
from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

pytestmark = pytest.mark.skipif(not os.environ.get("CHECKME_TEST_DATABASE_URL", ""), reason="CHECKME_TEST_DATABASE_URL not set")

MORNING = datetime(2026, 12, 21, 2, 30, tzinfo=timezone.utc)  # 08:00 in Asia/Kolkata
NOON = datetime(2026, 12, 21, 6, 30, tzinfo=timezone.utc)
EVENING = datetime(2026, 12, 21, 13, 30, tzinfo=timezone.utc)  # 19:00 in Asia/Kolkata


def _board(now, needs=()):
    board = assemble(now=now, tz="Asia/Kolkata", name="Asha", agents=[], jobs=[], tasks=[], replies=[], alerts=[])
    return {**board, "needs_you": list(needs)}


async def _seed(factory):
    from app.models import AdminItem, Commitment, Workflow, WorkflowRun

    user, _ = await _user_with_agents(factory)
    async with factory() as db:
        promise = Commitment(user_id=user.id, text="Send the site plan", counterparty="Mira", due_at=NOON + timedelta(hours=5))
        bill = AdminItem(user_id=user.id, kind="bill", vendor="Power company", amount="₹900", due_at=NOON - timedelta(days=1))
        flow = Workflow(user_id=user.id, name="Lesson summary", next_run_at=NOON + timedelta(hours=20))
        db.add_all([promise, bill, flow])
        await db.flush()
        for status, text in (("succeeded", "Three lessons"), ("failed", "")):
            db.add(WorkflowRun(workflow_id=flow.id, user_id=user.id, status=status, output=text, error="" if text else "No file", finished_at=NOON - timedelta(hours=1)))
        db.add(WorkflowRun(workflow_id=flow.id, user_id=user.id, status="succeeded", output="Old", finished_at=NOON - timedelta(days=2)))
        await db.commit()
        return user, promise.id, bill.id


@pytest.mark.asyncio
async def test_digest_lists_todos_finished_runs_and_what_runs_next(factory):  # noqa: F811
    from app.digest import service

    user, promise, bill = await _seed(factory)
    needs = [
        {"id": "job:1", "kind": "job", "work": "Plan the trip", "need": "Needs your OK", "detail": "Needs your approval", "agent_name": "Tutor", "href": "/approvals"},
        {"id": "reply:1", "kind": "reply", "asks": False, "detail": "All done", "agent_name": "Tutor", "href": "/chat"},
        {"id": "reply:2", "kind": "reply", "asks": True, "detail": "Which class?", "agent_name": "Tutor", "href": "/chat"},
    ]
    async with factory() as db:
        d = await service.build(db, user, _board(NOON, needs), NOON)
    assert [t["id"] for t in d["todo"]] == ["job:1", "reply:2", f"bill:{bill}", f"commitment:{promise}"]
    assert (d["todo"][0]["title"], d["todo"][0]["detail"]) == ("Plan the trip", "Tutor · Needs your OK")
    assert service.events_view([{"title": "Call", "attendees": ["Mira Shah <mira@example.com>", "ravi@example.com"]}])[0]["people"] == ["Mira Shah", "ravi@example.com"]
    assert [t["overdue"] for t in d["todo"]] == [False, False, True, False]
    assert sorted((r["title"], r["ok"], r["detail"]) for r in d["done"]) == [("Lesson summary", False, "No file"), ("Lesson summary", True, "Three lessons")]
    assert [r["title"] for r in d["routines"]] == ["Lesson summary"]


@pytest.mark.asyncio
async def test_only_the_owner_can_tick_an_item_off(factory):  # noqa: F811
    from app.digest import service

    user, promise, bill = await _seed(factory)
    other, _ = await _user_with_agents(factory)
    async with factory() as db:
        assert not await service.finish(db, other.id, "commitment", promise)
        assert not await service.finish(db, other.id, "bill", bill)
        assert not await service.finish(db, user.id, "anything", promise)
        assert await service.finish(db, user.id, "commitment", promise)
        assert await service.finish(db, user.id, "bill", bill)
        assert not await service.finish(db, user.id, "bill", bill)
        assert (await service.build(db, user, _board(NOON), NOON))["todo"] == []


@pytest.mark.asyncio
async def test_a_morning_and_an_evening_update_once_each(factory):  # noqa: F811
    from app.digest import service
    from app.nudges import service as nudges

    user, *_ = await _seed(factory)
    reads = []

    async def calendar(db, u, hours):
        reads.append(hours)
        return [{"title": "Site visit", "start_iso": "2026-12-21T04:00:00+00:00"}, {"title": "Review", "start_iso": "2026-12-22T05:00:00+00:00"}], True

    async with factory() as db:
        assert await service.updates(db, user, NOON, calendar) == [] and not reads
        [am] = await service.updates(db, user, MORNING, calendar)
        assert am["title"] == "Your day: 1 meeting, 2 things to do" and am["body"] == "First up: Site visit at 9:30 AM."
        assert await nudges.add(db, user.id, **am)
        await db.commit()
        reads.clear()
        assert await service.updates(db, user, MORNING + timedelta(minutes=5), calendar) == [] and not reads
        [pm] = await service.updates(db, user, EVENING, calendar)
        assert pm["title"].startswith("Today: ") and pm["body"] == "Tomorrow starts with Review at 10:30 AM."
    quiet, _ = await _user_with_agents(factory)
    async with factory() as db:
        assert await service.updates(db, quiet, MORNING, None) == []
