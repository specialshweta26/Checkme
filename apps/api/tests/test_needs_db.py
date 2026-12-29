"""Needs you against a real Postgres (docs/NEEDS_YOU.md): every source in one list, the most urgent first, only the user's
own things, and "remind me tomorrow".

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

pytestmark = pytest.mark.skipif(not os.environ.get("CHECKME_TEST_DATABASE_URL", ""), reason="CHECKME_TEST_DATABASE_URL not set")


async def _seed(factory, now):
    from app.agent.confirm import sign_confirm
    from app.models import AdminItem, AgentJob, ChatMessage, ChatSession, Commitment, Goal, InboxItem, Workflow, WorkflowRun

    user, (chief, *_) = await _user_with_agents(factory)
    async with factory() as db:
        token = sign_confirm("tool", {"to": "a@b.co"})
        chat = ChatSession(user_id=user.id, title="Trip", state={}, agent_id=chief.id, channel="main")
        goal_chat = ChatSession(user_id=user.id, title="Read", state={}, agent_id=chief.id)
        flow = Workflow(user_id=user.id, name="Weekly report")
        db.add_all([chat, goal_chat, flow])
        await db.flush()
        db.add_all([
            ChatMessage(session_id=chat.id, user_id=user.id, role="assistant", content="Ready to send.", request_id="r1",
                        meta={"pending_confirms": [{"token": token, "title": "Send the email", "preview": {"to": "a@b.co", "body": "Hello Ana"}}]}),
            AgentJob(user_id=user.id, agent_id=chief.id, title="Find a venue", prompt="Find a venue", status="waiting_input",
                     meta={"question": {"question": "Which day?", "options": ["Friday", "Saturday"]}}),
            WorkflowRun(workflow_id=flow.id, user_id=user.id, trigger="schedule", status="awaiting_approval"),
            InboxItem(user_id=user.id, connector_id=uuid.uuid4(), message_id="m1", subject="Signed lease", sender="Priya Nair <priya@example.com>",
                      classification="reply", summary="Asks for the lease today.", draft="Hi Priya", alert_reason="urgent", alert_state="new", alerted_at=now),
            AdminItem(user_id=user.id, kind="invoice", vendor="Banyan Studio", amount="₹18,000", due_at=now + timedelta(days=4)),
            Commitment(user_id=user.id, text="Send the site plan", counterparty="Mira", due_at=now + timedelta(hours=5)),
            Goal(user_id=user.id, short_id="g1", text="Read a book a month", status="active",
                 coach={"session_id": str(goal_chat.id), "last_at": (now - timedelta(hours=3)).isoformat(), "last_message": "Did you finish it?"}),
            Goal(user_id=user.id, short_id="g2", text="Run 10 km", status="proposed", note="You looked up races."),
        ])  # fmt: skip
        await db.commit()
        return user, goal_chat.id


@pytest.mark.asyncio
async def test_every_source_is_listed_once_most_urgent_first(factory):  # noqa: F811
    from app.needs import service

    now = datetime.now(timezone.utc)
    user, _ = await _seed(factory, now)
    stranger, _ = await _user_with_agents(factory)
    async with factory() as db:
        out = await service.listing(db, user, now)
        assert (await service.listing(db, stranger, now))["items"] == []
    kinds = [i["kind"] for i in out["items"]]
    assert kinds[0] == "chat" and set(kinds[1:4]) == {"question", "run", "mail"}
    assert kinds[4:6] == ["promise", "bill"] and set(kinds[6:]) == {"checkin", "goal"}
    assert out["count"] == 8 and out["counts"] == {"approvals": 3, "replies": 2, "bills": 1, "goals": 2}
    by = {i["kind"]: i for i in out["items"]}
    assert by["chat"]["text"] == "Hello Ana" and by["chat"]["lines"] == ["To: a@b.co"] and by["chat"]["expires_at"]
    assert by["mail"]["who"] == "Priya Nair" and by["mail"]["draft"] == "Hi Priya" and by["mail"]["quote"]["text"] == "Asks for the lease today."
    assert by["bill"]["title"] == "Pay Banyan Studio" and by["bill"]["who"] == "₹18,000"
    assert by["checkin"]["text"] == "Did you finish it?" and by["question"]["options"] == ["Friday", "Saturday"]


@pytest.mark.asyncio
async def test_a_check_in_leaves_once_it_is_answered(factory):  # noqa: F811
    from app.models import ChatMessage
    from app.needs import service

    now = datetime.now(timezone.utc)
    user, chat = await _seed(factory, now)
    async with factory() as db:
        db.add(ChatMessage(session_id=chat, user_id=user.id, role="user", content="Yes, last night", request_id="r2", meta={}))
        await db.commit()
        assert "checkin" not in [i["kind"] for i in await service.items(db, user, now)]


@pytest.mark.asyncio
async def test_later_hides_an_item_until_its_reminder(factory):  # noqa: F811
    from app.needs import service

    now = datetime.now(timezone.utc)
    user, _ = await _seed(factory, now)
    async with factory() as db:
        rows = {i["kind"]: i["id"] for i in await service.items(db, user, now)}
        until = await service.later(db, user, rows["mail"], now)
        assert until > now
        assert rows["mail"] not in [i["id"] for i in await service.items(db, user, now)]
        assert rows["mail"] in [i["id"] for i in await service.items(db, user, until + timedelta(minutes=1))]
        assert await service.later(db, user, rows["mail"], until + timedelta(minutes=1)) > until  # and again the next day
        with pytest.raises(ValueError):
            await service.later(db, user, rows["chat"], now)  # it runs out in minutes
        with pytest.raises(LookupError):
            await service.later(db, user, "mail:nope", now)


@pytest.mark.asyncio
async def test_a_plan_can_be_decided_with_exactly_what_the_list_sent(factory):  # noqa: F811
    """The page posts an item's own fields back, so one that has no token must not carry an empty one."""
    from app.approvals import service as approvals
    from app.approvals.routes import DecideIn
    from app.models import AgentJob
    from app.needs import service

    user, (chief, *_) = await _user_with_agents(factory)
    async with factory() as db:
        db.add(AgentJob(user_id=user.id, agent_id=chief.id, title="Tidy", prompt="Tidy", status="planned", meta={"plan": {"steps": ["Read it"]}}))
        await db.commit()
        (item,) = (await service.listing(db, user, datetime.now(timezone.utc)))["items"]
        sent = DecideIn(decisions=[{**{k: item[k] for k in ("id", "kind", "job_id", "token") if k in item}, "approve": False}])
        out = await approvals.decide(db, user, [d.model_dump() for d in sent.decisions])
        assert out[0]["ok"] and (await service.listing(db, user, datetime.now(timezone.utc)))["items"] == []


def test_what_ran_out_comes_after_everything_that_can_still_be_done():
    from app.needs.service import order

    old, older = ({"tier": 9, "expired": True, "expires_at": t, "id": n} for t, n in ((200, "old"), (100, "older")))
    news = {"tier": 5, "since": "2026-12-28", "id": "mail"}
    assert [i["id"] for i in sorted([older, old, news], key=order)] == ["mail", "old", "older"]


def test_what_ran_out_is_not_counted():
    from app.needs.service import waiting

    assert waiting([{"id": "a"}, {"id": "b", "expired": True}, {"id": "c", "expired": False}]) == 2


@pytest.mark.asyncio
async def test_mail_from_the_users_own_address_asks_for_no_reply(factory):  # noqa: F811
    from app.digest.service import _counts
    from app.inbox.alerts import OWN_MAIL
    from app.models import InboxItem
    from app.needs import service

    now = datetime.now(timezone.utc)
    user, _ = await _user_with_agents(factory)
    async with factory() as db:
        for n, draft in (("own", OWN_MAIL), ("other", "Hi Ana"), ("empty", "")):
            db.add(InboxItem(user_id=user.id, connector_id=uuid.uuid4(), message_id=n, subject=n, sender="A <a@b.co>", classification="respond",
                             draft=draft, ai_draft=draft))  # fmt: skip
        await db.commit()
        assert {i["title"] for i in await service.items(db, user, now)} == {"other", "empty"}
        assert (await _counts(db, user.id, now, ""))["mail"] == 2
