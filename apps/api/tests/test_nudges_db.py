"""The nudge engine against a real Postgres (docs/NUDGES.md): each nudge is made and pushed once however many workers
run, quiet hours hold pushes, settings turn kinds off, and snooze / dismiss / done behave.

Skipped unless CHECKME_TEST_DATABASE_URL is set (see tests/test_user_memory_db.py).
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - the fixture is used by name

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")

NOON = datetime.now(timezone.utc).replace(hour=6, minute=30, second=0, microsecond=0) + timedelta(days=1)  # 12:00 in Asia/Kolkata, never in the past
LATE = NOON + timedelta(hours=10, minutes=30)  # 22:30 in Asia/Kolkata (quiet hours)


@pytest.fixture
def pushes(monkeypatch):
    """Record pushes instead of sending them."""
    sent: list[tuple] = []

    async def notify_user(db, user_id, text, *, channel="", notify=""):
        sent.append(("channel", user_id, text))
        return "sent"

    async def online(user_id):
        return True

    async def enqueue(user_id, tool, args):
        sent.append(("desktop", user_id, args["title"]))
        return "job"

    monkeypatch.setattr("app.channels.service.notify_user", notify_user)
    monkeypatch.setattr("app.desktop.agent.is_online", online)
    monkeypatch.setattr("app.desktop.agent.enqueue", enqueue)
    return sent


async def _user(factory, now=NOON):
    from app.models import AuthSession

    user, _ = await _user_with_agents(factory)
    async with factory() as db:
        db.add(AuthSession(user_id=user.id, expires_at=now + timedelta(days=60), revoked=False))
        await db.commit()
    return user


async def _scan(factory, user, now, calendar=None):
    from app.nudges import engine

    async with factory() as db:
        assert await engine.claim(db, user.id, now, force=True)
        return await engine.scan_user(db, user, now, calendar, force=True)


async def _mine(factory, user, **where):
    from app.models import Nudge

    async with factory() as db:
        q = select(Nudge).where(Nudge.user_id == user.id)
        for k, v in where.items():
            q = q.where(getattr(Nudge, k) == v)
        return (await db.execute(q.order_by(Nudge.id))).scalars().all()


async def test_commitment_nudged_and_pushed_once_across_workers(factory, pushes):
    from app.models import Commitment, InboxItem
    from app.nudges import engine

    user = await _user(factory)
    async with factory() as db:
        db.add(InboxItem(user_id=user.id, connector_id=uuid.uuid4(), message_id="m-77", subject="Deck"))
        db.add(Commitment(user_id=user.id, text="Send Asha the Q4 deck", counterparty="Asha", due_at=NOON + timedelta(hours=5),
                          status="open", message_id="m-77"))  # fmt: skip
        await db.commit()
    # Two workers claim at once: one wins the lease.
    async with factory() as a, factory() as b:
        wins = await asyncio.gather(engine.claim(a, user.id, NOON, force=True), engine.claim(b, user.id, NOON, force=True))
    assert sorted(wins) == [False, True]
    async with factory() as db:
        assert await engine.scan_user(db, user, NOON, None) == 1
    assert await _scan(factory, user, NOON + timedelta(minutes=6)) == 0  # the same key is never made twice
    # Two workers send and push at once: one in-app nudge, one push per route.
    await asyncio.gather(engine.send_due(factory, NOON), engine.send_due(factory, NOON))
    await asyncio.gather(engine.push_due(factory, NOON), engine.push_due(factory, NOON))
    rows = await _mine(factory, user)
    assert len(rows) == 1
    n = rows[0]
    assert n.status == "sent" and n.push_state == "done" and n.kind == "commitment"
    assert n.title == "Due today 5:00 PM: Send Asha the Q4 deck" and "You promised Asha." in n.body
    assert n.href.startswith("/inbox?mail=") and n.delivered == {"desktop": "sent", "channel": "sent", "web": "none"}
    mine = [p for p in pushes if p[1] == user.id]
    assert [p[0] for p in mine] == ["desktop", "channel"]
    assert "Open the email: " in mine[1][2]
    await engine.push_due(factory, NOON + timedelta(minutes=1))
    assert len([p for p in pushes if p[1] == user.id]) == 2


async def test_quiet_hours_hold_pushes_but_not_reminders(factory, pushes):
    from app.models import AdminItem
    from app.nudges import engine, service

    user = await _user(factory)
    async with factory() as db:
        db.add(AdminItem(user_id=user.id, kind="bill", vendor="Airtel", amount="₹999", due_at=LATE + timedelta(days=1)))
        await db.commit()
        await service.set_reminder(db, user, "Call mom", LATE)
    await _scan(factory, user, LATE)
    await engine.send_due(factory, LATE)
    await engine.push_due(factory, LATE)
    bill = (await _mine(factory, user, kind="bill"))[0]
    reminder = (await _mine(factory, user, kind="reminder"))[0]
    assert bill.status == "sent" and bill.push_state == "held"  # in the app now, pushed after 08:00
    assert bill.push_at == NOON + timedelta(hours=20)  # 08:00 the next morning
    assert bill.title.startswith("Due tomorrow") and "Airtel (₹999)" in bill.title
    assert reminder.push_state == "done"  # the user picked the time
    assert [p[2] for p in pushes if p[1] == user.id and p[0] == "desktop"] == ["Lumio: Call mom"]
    await engine.push_due(factory, bill.push_at + timedelta(minutes=1))
    assert (await _mine(factory, user, kind="bill"))[0].push_state == "done"


async def test_seen_during_quiet_hours_is_not_pushed_later(factory, pushes):
    from app.models import AdminItem
    from app.nudges import engine, service

    user = await _user(factory)
    async with factory() as db:
        db.add(AdminItem(user_id=user.id, kind="invoice", vendor="AWS", due_at=LATE + timedelta(days=2)))
        await db.commit()
    await _scan(factory, user, LATE)
    await engine.send_due(factory, LATE)
    async with factory() as db:
        assert await service.mark_seen(db, user.id) == 1
    await engine.push_due(factory, LATE + timedelta(hours=10))
    n = (await _mine(factory, user))[0]
    assert n.push_state == "skipped" and n.delivered["skip"] == "seen in the app"
    assert not [p for p in pushes if p[1] == user.id]


async def test_kinds_off_and_all_off(factory, pushes):
    from app.models import Commitment
    from app.nudges import engine, service

    user = await _user(factory)
    async with factory() as db:
        db.add(Commitment(user_id=user.id, text="Reply to legal", due_at=NOON + timedelta(hours=2), status="open"))
        await db.commit()
        await service.save_settings(db, user.id, {"kinds": {"commitment": False}})
    assert await _scan(factory, user, NOON) == 0
    async with factory() as db:
        await service.save_settings(db, user.id, {"kinds": {"commitment": True}, "on": False})
    assert await _scan(factory, user, NOON + timedelta(minutes=6)) == 0
    async with factory() as db:
        await service.save_settings(db, user.id, {"on": True, "desktop": False, "channel": False, "web": False})
    assert await _scan(factory, user, NOON + timedelta(minutes=12)) == 1
    await engine.send_due(factory, NOON + timedelta(minutes=12))
    await engine.push_due(factory, NOON + timedelta(minutes=12))
    n = (await _mine(factory, user))[0]
    assert n.status == "sent" and n.push_state == "skipped" and n.delivered["skip"] == "pushes off"
    with pytest.raises(ValueError):
        async with factory() as db:
            await service.save_settings(db, user.id, {"kinds": {"nope": True}})


async def test_snooze_dismiss_and_done(factory, pushes):
    from app.models import Commitment
    from app.nudges import engine, service

    user = await _user(factory)
    async with factory() as db:
        c1 = Commitment(user_id=user.id, text="Pay the plumber", due_at=NOON - timedelta(hours=3), status="open")
        c2 = Commitment(user_id=user.id, text="Sign the lease", due_at=NOON + timedelta(hours=3), status="open")
        db.add_all([c1, c2])
        await db.commit()
    await _scan(factory, user, NOON)
    await engine.send_due(factory, NOON)
    await engine.push_due(factory, NOON)
    overdue = (await _mine(factory, user, dedupe_key=f"commitment:{c1.id}:overdue:{(NOON - timedelta(hours=3)).strftime('%Y%m%dT%H%M')}"))[0]
    soon = next(n for n in await _mine(factory, user) if n.source.get("commitment_id") == c2.id)
    assert overdue.title == "Overdue: Pay the plumber"
    async with factory() as db:
        snoozed = await service.snooze(db, user, overdue.id, NOON + timedelta(hours=1))
        assert snoozed.status == "pending" and snoozed.snoozes == 1
        with pytest.raises(KeyError):
            await service.snooze(db, type("U", (), {"id": uuid.uuid4(), "timezone": ""})(), overdue.id, "1h")
    await engine.send_due(factory, NOON + timedelta(minutes=30))
    assert (await _mine(factory, user, id=overdue.id))[0].status == "pending"  # not yet
    await engine.send_due(factory, NOON + timedelta(hours=1, minutes=1))
    await engine.push_due(factory, NOON + timedelta(hours=1, minutes=1))
    again = (await _mine(factory, user, id=overdue.id))[0]
    assert again.status == "sent" and again.push_state == "done"
    assert len([p for p in pushes if p[1] == user.id and p[0] == "desktop"]) == 3  # both, then the snoozed one again
    async with factory() as db:
        await service.close(db, user, overdue.id, "done")
        await service.close(db, user, soon.id, "dismissed")
        assert (await db.get(Commitment, c1.id)).status == "done"
        assert (await db.get(Commitment, c2.id)).status == "open"
        with pytest.raises(ValueError):
            await service.snooze(db, user, soon.id, "1h")
    assert await _scan(factory, user, NOON + timedelta(hours=2)) == 0  # closed ones aren't made again


async def test_meetings_ahead_moved_and_expired(factory, pushes):
    from app.nudges import engine

    user = await _user(factory)
    start = NOON + timedelta(minutes=45)
    events = [{"event_id": "e9", "title": "Acme sync", "start_iso": start.isoformat(), "attendees": ["Ravi"], "attendee_count": 2}]

    async def calendar(db, u, hours):
        return events, True

    assert await _scan(factory, user, NOON, calendar) == 2  # "starts soon" (later) and "prepare the brief" (now)
    await engine.send_due(factory, NOON)
    brief, meeting = (await _mine(factory, user, kind="brief"))[0], (await _mine(factory, user, kind="meeting"))[0]
    assert brief.status == "sent" and meeting.status == "pending" and meeting.notify_at == start - timedelta(minutes=10)
    # The meeting moves: the pending "starts soon" expires and a new one is made for the new time.
    events[0]["start_iso"] = (start + timedelta(minutes=30)).isoformat()
    assert await _scan(factory, user, NOON + timedelta(minutes=11), calendar) == 2
    assert (await _mine(factory, user, id=meeting.id))[0].status == "expired"
    # A calendar read that failed expires nothing.
    async def broken(db, u, hours):
        return [], False

    await _scan(factory, user, NOON + timedelta(minutes=22), broken)
    pending = await _mine(factory, user, kind="meeting", status="pending")
    assert len(pending) == 1
    # Sent too late (the worker was down until after it began): expired, never pushed.
    await engine.send_due(factory, start + timedelta(minutes=40))
    assert (await _mine(factory, user, id=pending[0].id))[0].status == "expired"


async def test_waiting_work(factory, pushes):
    from app.models import AgentJob

    user = await _user(factory)
    async with factory() as db:
        db.add(AgentJob(user_id=user.id, title="Email the landlord", prompt="x", status="waiting_approval", meta={},
                        updated_at=NOON - timedelta(hours=1)))  # fmt: skip
        await db.commit()
    assert await _scan(factory, user, NOON) == 1
    rows = await _mine(factory, user)
    assert [n.title for n in rows] == ["Waiting for your OK: Email the landlord"] and rows[0].href.startswith("/needs?job=")  # that item, not the list
    assert await _scan(factory, user, NOON + timedelta(hours=1)) == 0


async def test_hourly_push_limit(factory, pushes):
    from app.nudges import engine, service

    user = await _user(factory)
    async with factory() as db:
        for i in range(engine.MAX_PUSH_PER_HOUR + 2):
            await service.set_reminder(db, user, f"Reminder {i}", NOON)
    await engine.send_due(factory, NOON)
    await engine.push_due(factory, NOON)
    rows = await _mine(factory, user)
    assert sum(r.push_state == "done" for r in rows) == engine.MAX_PUSH_PER_HOUR
    assert sum(r.push_state == "skipped" and r.delivered.get("skip") == "hourly limit" for r in rows) == 2
    assert all(r.status == "sent" for r in rows)  # all still in the app


async def test_run_once_scans_signed_in_users(factory, pushes):
    from app.models import Commitment, Nudge, NudgeState
    from app.nudges import engine

    user = await _user(factory)
    async with factory() as db:
        db.add(Commitment(user_id=user.id, text="Book flights", due_at=NOON + timedelta(hours=1), status="open"))
        await db.commit()
    for _ in range(4):  # earlier tests' users may be due too; batches move on
        await engine.run_once(factory, NOON + timedelta(days=30), calendar=None)
        if await _mine(factory, user):
            break
    async with factory() as db:
        assert (await db.get(NudgeState, user.id)) is not None
        count = (await db.execute(select(func.count()).select_from(Nudge).where(Nudge.user_id == user.id))).scalar_one()
    assert count == 0  # the commitment is long overdue by then: not nudged on a first scan


async def test_the_same_reminder_asked_for_twice_comes_once(factory):
    from app.nudges import service

    user = await _user(factory)
    async with factory() as db:
        first = await service.set_reminder(db, user, "Cook dinner", LATE)
        assert (await service.set_reminder(db, user, "cook dinner", LATE)).id == first.id
        assert (await service.set_reminder(db, user, "Call mom", LATE)).id != first.id
        assert (await service.set_reminder(db, user, "Cook dinner", LATE + timedelta(days=1))).id != first.id


async def test_the_page_can_ask_what_a_notification_was_about(factory):
    from fastapi import HTTPException

    from app.nudges import engine, routes, service

    user, other = await _user(factory), await _user(factory)
    async with factory() as db:
        nid = (await service.set_reminder(db, user, "Record my weight", NOON, href="/chat?conversation=abc")).id
    await engine.send_due(factory, NOON)
    async with factory() as db:
        got = (await routes.one(nid, user=user, db=db))["nudge"]
        assert got["title"] == "Record my weight" and got["href"] == f"/chat?c=abc&nudge={nid}" and got["seen"]
        with pytest.raises(HTTPException):
            await routes.one(nid, user=other, db=db)


async def test_a_notification_whose_chat_was_deleted_starts_one_with_its_words(factory):
    from fastapi import HTTPException

    from app.models import ChatMessage, ChatSession
    from app.nudges import engine, routes, service

    user, other = await _user(factory), await _user(factory)
    gone = uuid.uuid4()
    async with factory() as db:
        here = ChatSession(user_id=user.id, title="Weight", state={})
        db.add(here)
        await db.commit()
        kept = await service.set_reminder(db, user, "Weigh in", NOON, href=f"/chat?c={here.id}")
        lost = await service.set_reminder(db, user, "Record my weight", NOON, href=f"/chat?conversation={gone}")
        kept_id, lost_id, here_id = kept.id, lost.id, str(here.id)
    await engine.send_due(factory, NOON)

    async def ask(who, **body):
        async with factory() as db:
            return (await routes.open_chat(routes.OpenChatIn(**body), user=who, db=db))["session_id"]

    assert await ask(user, nudge_id=kept_id) == here_id  # still there: that chat
    # An old link names only the chat. The new chat is made once, and is used from then on.
    made = await ask(user, conversation=str(gone))
    assert made != str(gone) and await ask(user, nudge_id=lost_id) == made
    async with factory() as db:
        said = (await db.execute(select(ChatMessage).where(ChatMessage.session_id == uuid.UUID(made)))).scalars().all()
        assert [(m.role, m.content) for m in said] == [("assistant", "Reminder: **Record my weight**")]
        assert (await db.get(ChatSession, uuid.UUID(made))).channel == "main"
    for who, body in ((other, {"nudge_id": lost_id}), (user, {"conversation": str(uuid.uuid4())}), (user, {"conversation": "x"})):
        with pytest.raises(HTTPException):
            await ask(who, **body)


async def test_an_assistant_sees_the_reminders_already_set_before_adding_one(factory):
    """The same walk came three times, each in other words: only the assistant can tell they mean the same."""
    import asyncio

    from app.agent import staff
    from app.nudges import service

    user, other = await _user(factory), await _user(factory)
    at = (service.now_utc() + timedelta(days=2)).replace(microsecond=0)

    async def ask(who, text, when=at, **more):
        async with factory() as db:
            return await staff.set_reminder(db, who, {"text": text, "when": when.isoformat(), **more})

    # Two chats at the same moment: one is set, the other is shown it.
    got = await asyncio.gather(ask(user, "Your walk starts in 30 minutes"), ask(user, "Walk reminder: 6:30 PM"))
    assert sorted(g["created"] for g in got) == [False, True]
    first = next(g for g in got if g["created"])["reminder"]
    assert [r["id"] for r in next(g for g in got if not g["created"])["already_set"]] == [first["id"]]

    # Another person's reminders are never shown.
    assert (await ask(other, "Walk"))["created"]

    # Something else at the same time, said to be so.
    call = await ask(user, "Call mom", different_from=[str(first["id"])])
    assert call["created"] and call["reminder"]["id"] != first["id"]

    # A change moves the one there is; someone else can't touch it.
    earlier = at - timedelta(minutes=15)
    moved = await ask(user, "Walk in 45 minutes", earlier, replaces=first["id"])
    assert moved["changed"] and moved["reminder"]["id"] == first["id"]
    assert "error" in await ask(other, "Mine now", earlier, replaces=first["id"])
    rows = await _mine(factory, user, kind="reminder")
    assert sorted((r.title, r.notify_at) for r in rows) == [("Call mom", at), ("Walk in 45 minutes", earlier)]

    # Far enough away: set straight off.
    assert (await ask(user, "Walk", at + timedelta(days=1)))["created"]
