"""What has to hold with many users and several servers: no loop stops at one small batch, processes share the work, a
waiting desktop app holds no connection, and a chat has one reply at a time whichever server took the message."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text

from app.jobs.drain import drain
from tests.test_nudges_db import NOON, _user, pushes  # noqa: F401 - fixture used by name
from tests.test_user_memory_db import _user_with_agents, factory  # noqa: F401 - fixture used by name

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
needs_db = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


@pytest.fixture
async def redis():
    from app import cache

    cache.reset_redis_for_tests()
    try:
        await cache.get_redis().ping()
    except Exception:  # noqa: BLE001
        pytest.skip("no Redis")
    yield cache.get_redis()
    from app.desktop import agent

    if agent._listener is not None:
        agent._listener.cancel()
        await asyncio.gather(agent._listener, return_exceptions=True)
    cache.reset_redis_for_tests()


async def test_drain_works_until_nothing_is_left():
    left, running, most = list(range(57)), 0, 0

    async def claim(n):
        return [left.pop() for _ in range(min(n, len(left)))]

    async def work(i):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.001)
        running -= 1
        return i

    done, late = await drain(claim, work, parallel=8, for_s=5)
    assert sorted(done) == list(range(57)) and not late and most == 8


async def test_drain_stops_claiming_when_time_is_up_but_finishes_what_it_took():
    taken = []

    async def claim(n):
        got = [len(taken) + i for i in range(n)]
        taken.extend(got)
        return got

    async def work(i):
        await asyncio.sleep(0.01)
        return i

    done, late = await drain(claim, work, parallel=4, for_s=0.05)
    assert late and sorted(done) == taken


async def test_drain_reports_a_failed_claim():
    async def claim(n):
        raise RuntimeError("database gone")

    with pytest.raises(RuntimeError):
        await drain(claim, None, parallel=3, for_s=1)


async def _laptop(factory, token: str, *, indexed: bool):
    from app.desktop import agent
    from app.models import Connector
    from app.security import encrypt

    user, _ = await _user_with_agents(factory)
    digest = agent._token_hash(token)
    async with factory() as db:
        db.add(Connector(user_id=user.id, slug=agent.LOCAL_SLUG, name="This computer", provider=agent.LOCAL_PROVIDER, kind="builtin", enabled=True,
                         credentials_enc=encrypt({"token_hash": digest}), agent_token_hash=digest if indexed else None))  # fmt: skip
        await db.commit()
    return user


@needs_db
async def test_a_desktop_token_is_found_directly_and_the_connection_is_released(factory):
    from app.desktop import agent

    new, old = f"new-{uuid.uuid4()}", f"old-{uuid.uuid4()}"
    a, b = await _laptop(factory, new, indexed=True), await _laptop(factory, old, indexed=False)
    async with factory() as db:
        for token, user in ((new, a), (old, b), (old, b)):  # one paired before the column existed is filled in
            found, row = await agent.authorize_token(db, token)
            assert found.id == user.id and row.agent_token_hash == agent._token_hash(token)
            assert not db.in_transaction()
        with pytest.raises(LookupError):
            await agent.authorize_token(db, "not a token")
        assert not db.in_transaction()


@needs_db
async def test_index_tokens_fixes_missing_and_outdated_hashes(factory):
    from app.desktop import agent
    from app.models import Connector

    token = f"t-{uuid.uuid4()}"
    user = await _laptop(factory, token, indexed=False)
    stale = await _laptop(factory, f"s-{uuid.uuid4()}", indexed=True)
    async with factory() as db:
        row = (await db.execute(select(Connector).where(Connector.user_id == stale.id, Connector.slug == agent.LOCAL_SLUG))).scalar_one()
        right, row.agent_token_hash = row.agent_token_hash, "0" * 64
        await db.commit()
    assert await agent.index_tokens(factory, batch=1) >= 2
    async with factory() as db:
        rows = {r.user_id: r.agent_token_hash for r in (await db.execute(select(Connector).where(Connector.slug == agent.LOCAL_SLUG))).scalars()}
    assert rows[user.id] == agent._token_hash(token) and rows[stale.id] == right
    assert await agent.index_tokens(factory) == 0


async def test_a_waiting_desktop_app_gets_its_command_at_once_without_holding_a_connection(redis):
    from app.desktop import agent

    users = [uuid.uuid4() for _ in range(60)]
    waits = [asyncio.create_task(agent.take_job(u, wait_s=10)) for u in users]
    await asyncio.sleep(1.5)
    assert len(redis.connection_pool._in_use_connections) <= 5  # 60 apps wait on one subscription
    sent = time.monotonic()
    await agent.enqueue(users[7], "browser_open", {"url": "x"})
    job = await asyncio.wait_for(waits[7], 2)
    assert job["tool"] == "browser_open" and time.monotonic() - sent < 1
    assert not any(w.done() for i, w in enumerate(waits) if i != 7)
    for w in waits:
        w.cancel()
    await asyncio.gather(*waits, return_exceptions=True)
    assert not agent._waiting


async def test_a_command_queued_before_the_app_asks_is_not_missed(redis):
    from app.desktop import agent

    user = uuid.uuid4()
    await agent.enqueue(user, "exec", {})
    assert (await agent.take_job(user, wait_s=1))["tool"] == "exec"
    assert await agent.take_job(user, wait_s=1) is None


@needs_db
async def test_two_processes_scan_different_people(factory, monkeypatch):
    from app.models import NudgeState
    from app.nudges import engine

    now = NOON + timedelta(days=20)
    users = {(await _user(factory, now)).id for _ in range(40)}
    scanned = []

    async def scan_user(db, user, at, calendar=None, force=False):
        scanned.append(user.id)
        await db.execute(text("UPDATE nudge_states SET scanned_at = :n, lease_until = NULL WHERE user_id = :u"), {"n": at, "u": user.id})
        await db.commit()
        return 1

    monkeypatch.setattr(engine, "scan_user", scan_user)
    await asyncio.gather(engine.scan_due(factory, now, None), engine.scan_due(factory, now, None))
    mine = [u for u in scanned if u in users]
    assert sorted(map(str, mine)) == sorted(map(str, users))
    async with factory() as db:
        assert (await db.get(NudgeState, mine[0])).scanned_at == now


@needs_db
async def test_reminders_due_at_the_same_minute_all_go_out_in_one_pass(factory, pushes):
    from app.models import Nudge
    from app.nudges import engine

    now = NOON + timedelta(days=3)
    user = await _user(factory, now)
    others = [await _user(factory, now) for _ in range(12)]
    async with factory() as db:
        for i in range(260):
            db.add(Nudge(user_id=([user] + others)[i % 13].id, kind="reminder", dedupe_key=f"many:{i}", title=f"r{i}", notify_at=now))
        await db.commit()
    await engine.send_due(factory, now)
    await engine.push_due(factory, now)
    async with factory() as db:
        states = (await db.execute(select(Nudge.status, Nudge.push_state).where(Nudge.dedupe_key.like("many:%")))).all()
    assert len(states) == 260 and {s for s, _ in states} == {"sent"} and not {p for _, p in states} & {"due"}
    assert len({p[1] for p in pushes if p[0] == "desktop"} & {u.id for u in [user] + others}) == 13


async def _running_turn(factory, alive_in):
    from app.models import ChatMessage, ChatSession

    user, _ = await _user_with_agents(factory)
    pid, rid = uuid.uuid4().hex, uuid.uuid4().hex[:12]
    async with factory() as db:
        sess = ChatSession(user_id=user.id, title="t", state={})
        db.add(sess)
        await db.flush()
        db.add(ChatMessage(session_id=sess.id, user_id=user.id, role="user", content="Write the plan", request_id=rid, meta={}))
        await db.flush()
        msg = ChatMessage(session_id=sess.id, user_id=user.id, role="assistant", content="Chief is working on this…", request_id=rid,
                          meta={"in_progress": True, "progress_id": pid})  # fmt: skip
        db.add(msg)
        await db.commit()
    if alive_in is not None:
        from app.agent.progress import _alive_key

        await alive_in.set(_alive_key(user.id, pid), "1", ex=60)
    return user, sess, msg, pid, rid


@needs_db
async def test_a_new_message_interrupts_a_reply_running_on_another_server(factory, redis, monkeypatch):
    from app.agent import cancel
    from app.chat import routes
    from app.models import ChatMessage

    monkeypatch.setattr("app.db.SessionLocal", factory)
    user, sess, msg, pid, rid = await _running_turn(factory, redis)

    async def other_server():
        # Not registered in this process's list, as on another server: it only sees the flag.
        run = cancel.Run(key=rid, user_id=str(user.id), kind="turn", session_id=str(sess.id), request_id=rid, progress_id=pid)
        await cancel.watch(run, every_s=0.1)
        async with factory() as db:
            row = await db.get(ChatMessage, msg.id)
            row.content, row.meta = "Half a plan\n\n⏹ Stopped.", {**row.meta, "in_progress": False, "stopped": True, "steps": ["Read file"]}
            await db.commit()
        return run.reason

    other = asyncio.create_task(other_server())
    await asyncio.sleep(0.05)
    was = await routes._settle_running(user, sess, None)
    assert await other == "interrupted"
    assert was == {"text": "Write the plan", "partial": "Half a plan", "steps": ["Read file"]}


@needs_db
async def test_a_reply_whose_server_is_gone_does_not_hold_up_a_new_message(factory, redis, monkeypatch):
    from app.chat import routes

    monkeypatch.setattr("app.db.SessionLocal", factory)
    user, sess, *_ = await _running_turn(factory, None)
    started = time.monotonic()
    assert await routes._settle_running(user, sess, None) is None and time.monotonic() - started < 1


def test_an_old_or_new_stop_flag_is_read_the_same():
    from app.agent.cancel import stop_applies

    run = SimpleNamespace(started=time.time() - 5)
    now = time.time()
    assert stop_applies(f"{now}".encode(), run, by_session=True) and stop_applies(f"{now} interrupted".encode(), run, by_session=True)
    assert not stop_applies(f"{now - 60} interrupted", run, by_session=True)


@needs_db
async def test_only_old_internal_logs_are_tidied(factory):
    from app.models import ChannelInbound, RouteLog
    from app.ops import tidy

    now, me = datetime.now(timezone.utc), uuid.uuid4()
    async with factory() as db:
        for age, rid in ((45, "old"), (2, "new")):
            db.add(RouteLog(request_id=rid, user_id=me, path="x", created_at=now - timedelta(days=age)))
            db.add(ChannelInbound(message_id=f"{rid}-{me}", created_at=now - timedelta(days=age)))
        await db.commit()
    gone = await tidy.tidy(factory, now)
    assert gone["route_logs"] >= 1 and gone["channel_inbound"] >= 1
    async with factory() as db:
        assert (await db.execute(select(RouteLog.request_id).where(RouteLog.user_id == me))).scalars().all() == ["new"]
        assert await db.get(ChannelInbound, f"new-{me}") and not await db.get(ChannelInbound, f"old-{me}")
