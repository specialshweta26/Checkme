"""The goal coach against a real Postgres (docs/GOALS.md "Check-ins"): it writes first in the goal's chat and as a
notification, adapts when they answer or go quiet, keeps to quiet hours, and stops with the goal."""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from tests.test_nudges_db import _mine, _user
from tests.test_user_memory_db import factory  # noqa: F401 - the fixture is used by name

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")

NOW = datetime.now(timezone.utc).replace(hour=6, minute=30, second=0, microsecond=0) + timedelta(days=1)  # 12:00 in India
NIGHT = NOW + timedelta(hours=11)  # 23:00


def _says(**over):
    prompts = []

    async def model(prompt):
        prompts.append(prompt)
        at = over.get("next") or (NOW + timedelta(days=2)).isoformat()
        return json.dumps({"send": over.get("send", True), "message": over.get("message", "What was this morning's weight?"),
                           "notification": "Weight today?", "headline": "Week 1 under way", "next_check_in": at})  # fmt: skip

    model.prompts = prompts
    return model


async def _goal(factory, user, **over):
    from app.goals import service

    async with factory() as db:
        goal = await service.add_goal(db, user.id, over.pop("text", "Get to 80 kg"), **over)
        return goal


async def _get(factory, goal):
    from app.models import Goal

    async with factory() as db:
        return await db.get(Goal, goal.id)


async def _messages(factory, user):
    from app.models import ChatMessage

    async with factory() as db:
        return (await db.execute(select(ChatMessage).where(ChatMessage.user_id == user.id).order_by(ChatMessage.id))).scalars().all()


async def test_a_typed_goal_gets_a_first_message_and_a_nudge(factory):
    from app.goals import coach

    user = await _user(factory, NOW)
    goal = await _goal(factory, user, follow=True)
    async with factory() as db:
        assert goal.id in await coach.claim_due(db, datetime.now(timezone.utc) + timedelta(minutes=1))
        assert goal.id not in await coach.claim_due(db, datetime.now(timezone.utc) + timedelta(minutes=2))  # one worker has it
    model = _says(message="Where are you today, and by when?")
    out = await coach.check_in(factory, goal.id, NIGHT - timedelta(days=1), model=model)  # they just typed it: even at night
    assert out["sent"] and "no plan yet" in model.prompts[0]
    [msg] = await _messages(factory, user)
    assert msg.role == "assistant" and msg.meta["goal_id"] == goal.short_id
    [n] = await _mine(factory, user, kind="goal")
    assert n.body == "Weight today?" and f"c={msg.session_id}" in n.href
    after = await _get(factory, goal)
    assert after.coach["headline"] == "Week 1 under way" and after.checkin_at == NOW + timedelta(days=2)
    assert after.updated_at == goal.updated_at  # its own bookkeeping isn't the user's change


async def test_quiet_people_are_eased_off_then_left_alone_until_they_return(factory):
    from app.goals import coach

    user = await _user(factory, NOW)
    goal = await _goal(factory, user)
    now, gaps = NOW, []
    for _ in range(coach.REST_AFTER):
        out = await coach.check_in(factory, goal.id, now, model=_says(next=(now + timedelta(days=1)).isoformat()))
        assert out["sent"]
        gaps.append(out["next"] - now if out["next"] else None)
        now += timedelta(days=1)
    assert gaps[0] == timedelta(days=1) and gaps[2] >= timedelta(days=7) and gaps[-1] is None
    assert (await _get(factory, goal)).coach["resting"] is True
    async with factory() as db:
        await coach.record(db, user, goal.short_id, "Weighed in at 88 kg")
    back = await _get(factory, goal)
    assert back.checkin_at is not None and "resting" not in back.coach and back.coach["unanswered"] == 0


async def test_an_answer_in_the_chat_resets_the_count(factory):
    from app.goals import coach
    from app.models import ChatMessage

    user = await _user(factory, NOW)
    goal = await _goal(factory, user)
    await coach.check_in(factory, goal.id, NOW, model=_says())
    sess = (await _get(factory, goal)).coach["session_id"]
    async with factory() as db:
        db.add(ChatMessage(session_id=uuid.UUID(sess), user_id=user.id, role="user", content="89.4", created_at=NOW + timedelta(hours=1)))
        await db.commit()
        # The turn that answers knows what was asked; the one after it doesn't hear it again.
        goal = await _get(factory, goal)
        assert "Take it as given" in await coach.turn_note(db, user, sess, [goal], NOW)
        db.add(ChatMessage(session_id=uuid.UUID(sess), user_id=user.id, role="assistant", content="Down 0.6, well done."))
        await db.commit()
        assert "Take it as given" not in await coach.turn_note(db, user, sess, [goal], NOW)
    model = _says()
    talking = await coach.check_in(factory, goal.id, NOW + timedelta(hours=1, minutes=3), model=model)
    assert not talking["sent"] and not model.prompts  # they are writing there now
    await coach.check_in(factory, goal.id, NOW + timedelta(days=1), model=model)
    assert "89.4" in model.prompts[0] and (await _get(factory, goal)).coach["unanswered"] == 1


async def test_quiet_hours_off_switch_and_silence(factory):
    from app.goals import coach
    from app.nudges import service as nudges

    user = await _user(factory, NOW)
    goal = await _goal(factory, user)
    await coach.check_in(factory, goal.id, NOW, model=_says(send=False))
    assert await _messages(factory, user) == []
    async with factory() as db:  # it was checked before, so night means wait
        g = await coach.locked(db, user.id, goal.short_id)
        g.coach = {**g.coach, "last_at": NOW.isoformat()}
        await db.commit()
    model = _says()
    out = await coach.check_in(factory, goal.id, NIGHT, model=model)
    assert not model.prompts and out["later"].astimezone(nudges.zone("Asia/Kolkata")).hour == 8
    async with factory() as db:
        await coach.set_check_ins(db, user.id, goal.short_id, False)
        assert goal.id not in await coach.claim_due(db, NOW + timedelta(days=30))
    # a time the model picks inside quiet hours moves to the morning, unless they asked for it
    settings = nudges.settings_of(None)
    assert coach.next_time(NIGHT.isoformat(), "Asia/Kolkata", NOW, 0, settings, False) > NIGHT
    assert coach.next_time(NIGHT.isoformat(), "Asia/Kolkata", NOW, 0, settings, True) == NIGHT
    assert coach.next_time("rubbish", "Asia/Kolkata", NOW, 0, settings, True) == NOW + coach.DEFAULT_GAP


async def test_old_goals_are_picked_up_and_a_change_meanwhile_wins(factory):
    from app.goals import coach, service
    from app.models import Goal

    user = await _user(factory, NOW)
    old = NOW - timedelta(days=10)
    async with factory() as db:
        g = Goal(user_id=user.id, short_id="g1", text="Run a half marathon", status="active", created_at=old, updated_at=old, coach={}, plan={})
        db.add(g)
        await db.commit()
        assert g.id in await coach.claim_due(db, NOW)

    async def model(prompt):
        assert "wrote this goal down a while ago" in prompt
        async with factory() as db:
            await service.update_goal(db, user.id, "g1", text="Run a 10k")
        return json.dumps({"send": True, "message": "Still on?", "next_check_in": ""})

    out = await coach.check_in(factory, g.id, NOW, model=model)
    assert out == {"sent": False, "changed": True} and await _messages(factory, user) == []


async def test_plan_from_chat_links_and_stopping_with_the_goal(factory):
    from app.agent import staff
    from app.goals import coach, service, tools
    from app.models import ChatSession, Nudge, ScheduledTask

    user = await _user(factory, NOW)
    async with factory() as db:
        sess = ChatSession(user_id=user.id, title="Chat", state={})
        task = ScheduledTask(user_id=user.id, title="Weekly spend summary", instruction="x", schedule_kind="weekly", schedule_label="Every Monday",
                             next_run_at=NOW, status="active")  # fmt: skip
        db.add_all([sess, task])
        await db.commit()
        ctx = SimpleNamespace(db=db, user=user, agent=None, session_id=sess.id, used_tools=[], untrusted_seen=False, injections=[])
        t = {x.name: x for x in tools.tools(ctx)}
        made = json.loads(await t["goals_add"].ainvoke({
            "text": "Get to 80 kg", "about": "90 kg today, wants 80 by June.", "category": "Health", "steps": ["Weigh in weekly", "Three sessions a week"],
            "headline": "Starts Monday", "rhythm": "Mondays 9:30", "next_check_in": "2020-01-01T09:30",
        }))  # fmt: skip
        gid = made["goal"]["id"]
        assert "future" in made["check_in_problem"] and made["goal"]["next_check_in"]  # the plan is kept
        await staff.set_reminder(db, user, {"text": "Weigh in", "in_minutes": 60, "goal_id": gid}, session_id=sess.id)
        await coach.link(db, user.id, gid, "routine", str(task.id), task.title)
        await t["goals_log"].ainvoke({"id": gid, "title": "Weighed in at 89.4 kg", "headline": "89.4 kg, down 0.6", "steps_done": [1]})
        await t["goals_update"].ainvoke({"id": gid, "steps": ["Weigh in weekly", "Two sessions a week"]})
        goal = await service.get_goal(db, user.id, gid)
        page = await coach.detail(db, user, goal)
        assert [s["done"] for s in page["plan"]["steps"]] == [True, False] and page["headline"] == "89.4 kg, down 0.6"
        assert {x["kind"] for x in page["running"]} == {"routine", "reminder"}
        assert [a["title"] for a in page["activity"]] == ["Weighed in at 89.4 kg", "Routine set up", "Reminder set"]
        note = await coach.turn_note(db, user, sess.id, [goal])
        assert "Already set up" in note and "reminder “" in note and "routine “" in note
        assert "90 kg today" in note and "89.4" in note and await tools.followed_here(ctx)

        await service.update_goal(db, user.id, gid, status="done")
        await db.refresh(task)
        assert task.status == "paused" and (await db.execute(select(Nudge.status).where(Nudge.user_id == user.id))).scalars().all() == ["dismissed"]
        goal = await service.update_goal(db, user.id, gid, status="active")
        await db.refresh(task)
        assert task.status == "active" and goal.checkin_at is not None


async def test_a_calendar_event_shows_its_local_time_until_its_day_is_over(factory):
    from app.goals import coach

    user = await _user(factory, NOW)
    goal = await _goal(factory, user)
    async with factory() as db:
        for title, at in (("Sketch", NOW + timedelta(days=2)), ("Old one", NOW - timedelta(days=2))):
            await coach.record(db, user, goal.short_id, "Added", event={"title": title, "when": at.isoformat()})
        await coach.record(db, user, goal.short_id, "Added", event={"title": "Loose", "when": "some Saturday"})
    goal = await _get(factory, goal)
    shown = coach.events_of(goal, user.timezone or "", NOW)
    assert [(x["title"], at) for x, at in shown] == [("Sketch", NOW + timedelta(days=2)), ("Loose", None)]
    async with factory() as db:
        goal.coach = {**goal.coach, "session_id": str(uuid.uuid4())}
        note = await coach.turn_note(db, user, goal.coach["session_id"], [goal], NOW)
    assert "calendar event “Sketch” at" in note and "Old one” at" not in note


async def test_a_push_reaches_live_browsers_only(factory, monkeypatch):
    from app.models import AuthSession, PushSubscription
    from app.nudges import webpush
    from tests.test_webpush import AUTH, UA

    user = await _user(factory, NOW)
    hits, status = [], [201]

    class Client:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, content, headers):
            hits.append((url, headers["Authorization"]))
            return SimpleNamespace(status_code=status[0])

    async def fine(url):
        return url

    monkeypatch.setattr(webpush.httpx, "AsyncClient", Client)
    monkeypatch.setattr("app.connectors.urlsafety.validate_public_url", fine)
    url = f"https://push.example.com/{uuid.uuid4()}"
    async with factory() as db:
        sess = (await db.execute(select(AuthSession).where(AuthSession.user_id == user.id))).scalar_one()
        assert await webpush.send_user(db, user.id, {"title": "x"}) == "none"
        await webpush.subscribe(db, user.id, sess.id, url, UA, AUTH, False)
        assert await webpush.send_user(db, user.id, {"title": "x"}) == "sent" and hits[0][0] == url and hits[0][1].startswith("vapid t=")
        assert await webpush.send_user(db, user.id, {"title": "x"}, phones_only=True) == "none"
        sess.revoked = True
        await db.commit()
        assert await webpush.send_user(db, user.id, {"title": "x"}) == "none"  # signed out
        sess.revoked = False
        await db.commit()
        status[0] = 410
        assert await webpush.send_user(db, user.id, {"title": "x"}) == "failed"
        assert (await db.execute(select(PushSubscription).where(PushSubscription.endpoint == url))).scalar_one_or_none() is None


async def test_a_goal_that_uses_health_data_reads_it_at_check_ins(factory):
    from app.goals import coach
    from app.health import service as health
    from app.health.parse import read
    from app.nudges.service import zone

    user = await _user(factory, NOW)
    goal, plain = await _goal(factory, user), None
    async with factory() as db:
        await health.save(db, user.id, read({"steps": 6123}, zone(user.timezone or ""), datetime.now(timezone.utc)))
        plain = await coach.gather(db, user, goal, NOW, None)
        goal = await coach.save_plan(db, user, goal.short_id, uses_health=True, icon="🏃‍♀️")
        assert goal.coach["icon"] == "🏃‍♀️" and coach.as_icon("run") == ""
        await coach.record(db, user, goal.short_id, "Ran 2 km")
        assert list((await coach.active_days(db, user.id, user.timezone or "")).get(goal.short_id, []))
        assert "health_read" in await coach.turn_note(db, user, uuid.uuid4(), [goal], NOW) or goal.coach.get("session_id") is None
        data = await coach.gather(db, user, goal, NOW, None)
    assert "health_from_their_phone" not in plain and data["health_from_their_phone"]["measures"]["steps"]["latest"] == 6123


async def test_a_follow_up_asked_for_in_chat_comes_on_time(factory):
    """"Follow up in 2 minutes", at night, while still in that chat: it goes out then, with its notification."""
    from app.goals import coach
    from app.models import ChatMessage, Nudge

    user = await _user(factory, NOW)
    goal = await _goal(factory, user)
    await coach.check_in(factory, goal.id, NOW, model=_says())  # so it isn't new any more
    sess = uuid.UUID((await _get(factory, goal)).coach["session_id"])
    due = NIGHT + timedelta(minutes=2)
    async with factory() as db:
        db.add_all([ChatMessage(session_id=sess, user_id=user.id, role="user", content="Follow up in 2 min", created_at=NIGHT),
                    ChatMessage(session_id=sess, user_id=user.id, role="assistant", content="", created_at=NIGHT, meta={"in_progress": True})])
        await coach.save_plan(db, user, goal.short_id, next_check_in=due.isoformat())
        await db.commit()
    model = _says(send=False, message="Two minutes are up: how did it go?")
    held = await coach.check_in(factory, goal.id, due, model=model)
    assert held == {"sent": False, "later": due + coach.MOMENT} and not model.prompts  # its reply is still being written
    async with factory() as db:
        reply = (await db.execute(select(ChatMessage).where(ChatMessage.session_id == sess, ChatMessage.meta.contains({"in_progress": True})))).scalar_one()
        reply.content, reply.meta = "I will.", {}
        await db.commit()
    assert await coach.run_once(factory, due + coach.MOMENT, model=model) == 1
    assert "agreed with them" in model.prompts[0] and (await _messages(factory, user))[-1].content.startswith("Two minutes")
    async with factory() as db:
        last = (await db.execute(select(Nudge).where(Nudge.user_id == user.id).order_by(Nudge.id.desc()).limit(1))).scalar_one()
        assert last.source["any_hour"] is True
    assert "agreed_at" not in (await _get(factory, goal)).coach  # kept once; the usual rules hold again
    assert "later" in await coach.check_in(factory, goal.id, due + timedelta(minutes=30), model=model)


async def test_a_new_time_given_while_it_was_writing_stands(factory):
    from app.goals import coach

    user = await _user(factory, NOW)
    goal = await _goal(factory, user)
    async with factory() as db:
        await coach.claim_due(db, NOW)
    soon = NOW + timedelta(minutes=2)

    async def model(prompt):
        async with factory() as db:
            await coach.save_plan(db, user, goal.short_id, next_check_in=soon.isoformat())
        return json.dumps({"send": True, "message": "Hi", "next_check_in": ""})

    assert (await coach.check_in(factory, goal.id, NOW, model=model)) == {"sent": False, "changed": True}
    assert (await _get(factory, goal)).checkin_at == soon
