"""Inbox sync and triage, one job per user.

Each tick asks the database which users' inboxes are due (checked more than INTERVAL ago) and works on them in
parallel, each under a per-user lease in memory_learner_state (job "inbox"), so with several API instances a mailbox is
synced and triaged by one of them only, never twice. A new-mail notification (Microsoft Graph push) queues just that
user's mailbox for an immediate check instead of a sweep of everyone's.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text

from app.db import SessionLocal
from app.inbox.service import classify_pending, refresh_mailboxes
from app.jobs.drain import drain
from app.models import Connector, User, working

log = logging.getLogger(__name__)
INTERVAL_SEC = 90
INTERVAL = timedelta(seconds=INTERVAL_SEC)
WAKE_GAP_SEC = 5  # new mail often comes in bursts, so let them collect into one check
JOB = "inbox"
LEASE = timedelta(minutes=6)  # longer than a claimed user can wait plus their check; a stopped instance's frees up after it
ROUND_S = 60  # then mail triggers get their turn, and the round goes on
_behind = False  # the last round ended with users still due
_wake = asyncio.Event()
_urgent: set = set()  # users whose mailbox reported new mail since the last tick


WAKE_CHANNEL = "inbox:wake"


def wake_inbox(user_ids=None) -> None:
    """A mailbox reported new mail: check those users now rather than at their next turn. When this process only
    serves the web (PROCESS_ROLE=web), the worker process is told over Redis."""
    from app.config import get_settings

    if (get_settings().process_role or "all").strip().lower() == "web":
        try:
            asyncio.get_running_loop().create_task(_publish_wake(list(user_ids or [])))
        except RuntimeError:
            log.info("inbox wake not sent: no running loop")
        return
    if user_ids:
        _urgent.update(user_ids)
    _wake.set()


async def _publish_wake(user_ids: list) -> None:
    import json

    from app.cache import get_redis

    try:
        await get_redis().publish(WAKE_CHANNEL, json.dumps([str(u) for u in user_ids]))
    except Exception:  # noqa: BLE001 - the worker's own timer still checks within INTERVAL
        log.warning("inbox wake publish failed", exc_info=True)


async def wake_listener() -> None:
    """Worker side of wake_inbox: Redis messages from the web process become immediate checks."""
    import json
    import uuid

    from app.cache import get_redis

    while True:
        try:
            pubsub = get_redis().pubsub()
            await pubsub.subscribe(WAKE_CHANNEL)
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                try:
                    ids = [uuid.UUID(str(u)) for u in json.loads(message.get("data") or "[]")]
                except (ValueError, TypeError):
                    ids = []
                if ids:
                    _urgent.update(ids)
                _wake.set()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - reconnect after a Redis blip
            log.warning("inbox wake listener reconnecting", exc_info=True)
            await asyncio.sleep(5)


async def start_wake_listener() -> asyncio.Task:
    return asyncio.create_task(wake_listener(), name="inbox-wake-listener")


async def _wait_for_next_check() -> None:
    if _behind:
        return
    try:
        await asyncio.wait_for(_wake.wait(), timeout=INTERVAL_SEC)
        await asyncio.sleep(WAKE_GAP_SEC)
    except asyncio.TimeoutError:
        pass
    _wake.clear()


async def _mail_user_ids() -> list:
    """Every user with a connected mailbox (the learner uses this too)."""
    async with SessionLocal() as db:
        return list(
            (
                await db.execute(
                    select(Connector.user_id)
                    .where(Connector.enabled.is_(True), Connector.provider.in_(("gmail", "outlook")), working(Connector.user_id))
                    .distinct()
                )
            )
            .scalars()
            .all()
        )


async def ensure_states(db) -> None:
    """Every user with a mailbox gets a row to take turns on."""
    await db.execute(text(
        "INSERT INTO memory_learner_state (user_id, job, last_error) "
        "SELECT DISTINCT c.user_id, CAST(:job AS VARCHAR), '' FROM connectors c "
        "WHERE c.enabled AND c.provider IN ('gmail', 'outlook') AND NOT EXISTS "
        "(SELECT 1 FROM memory_learner_state s WHERE s.user_id = c.user_id AND s.job = :job) ON CONFLICT DO NOTHING"
    ), {"job": JOB})
    await db.commit()


async def claim_due(db, limit: int) -> list:
    """Take the lease of up to ``limit`` users whose inbox check is due, longest-waiting first. Rows another process is
    taking are skipped, so each process added checks different mailboxes."""
    now = datetime.now(timezone.utc)
    rows = await db.execute(text(
        "UPDATE memory_learner_state SET lease_until = :lease WHERE job = :job AND user_id IN ("
        "SELECT s.user_id FROM memory_learner_state s WHERE s.job = :job "
        "AND (s.last_run_at IS NULL OR s.last_run_at < :due) AND (s.lease_until IS NULL OR s.lease_until < :now) "
        "AND EXISTS (SELECT 1 FROM connectors c WHERE c.user_id = s.user_id AND c.enabled AND c.provider IN ('gmail', 'outlook')) "
        "ORDER BY s.last_run_at NULLS FIRST LIMIT :lim FOR UPDATE OF s SKIP LOCKED) RETURNING user_id"
    ), {"job": JOB, "due": now - INTERVAL, "now": now, "lease": now + LEASE, "lim": limit})
    ids = [r[0] for r in rows.all()]
    await db.commit()
    return ids


async def check_user(session_factory, user_id, *, urgent: bool = False, claimed: bool = False) -> int | None:
    """Sync and triage one user's inbox under their lease. None when another instance has it or it isn't due."""
    from app.memory_engine.learn import claim_job, finish_job

    async with session_factory() as db:
        if not claimed and not await claim_job(db, user_id, JOB, timedelta(0) if urgent else INTERVAL - timedelta(seconds=10), LEASE):
            return None
        from app.agent.meter import metered, over_budget

        error, arrived = "", 0
        try:
            user = await db.get(User, user_id)
            if user is not None and not user.stopped:
                with metered(user_id, "inbox"):
                    arrived = await asyncio.wait_for(refresh_mailboxes(db, user, unread_only=False, classify=False), timeout=45)
                    # Over today's background budget: only the rules tier (no model) until tomorrow.
                    rules_only = await over_budget(db, user_id)
                    await asyncio.wait_for(classify_pending(db, user, rules_only=rules_only), timeout=90)
        except Exception as exc:  # noqa: BLE001 - one user's mailbox must not stop the others
            error = f"{type(exc).__name__}: {exc}"
            log.info("inbox check failed for user %s", user_id, exc_info=True)
            await db.rollback()
        await finish_job(db, user_id, JOB, error)
        return arrived


async def check_due(session_factory=None) -> int:
    """Users who reported new mail first, then everyone due, inbox_parallel_users at a time."""
    global _behind
    from app.config import get_settings

    session_factory = session_factory or SessionLocal
    async with session_factory() as db:
        await ensure_states(db)

    async def take(n: int) -> list:
        if _urgent:  # looked at every time, so new mail doesn't wait for a long round to end
            now = list(_urgent)
            _urgent.difference_update(now)
            return [(u, True) for u in now]
        async with session_factory() as db:
            return [(u, False) for u in await claim_due(db, n)]

    async def check(item) -> int:
        user_id, urgent = item
        try:
            return await check_user(session_factory, user_id, urgent=urgent, claimed=not urgent) or 0
        except Exception:  # noqa: BLE001 - one user's mailbox must not stop the others
            log.exception("inbox check failed for user %s", user_id)
            return 0

    counts, _behind = await drain(take, check, parallel=get_settings().inbox_parallel_users, for_s=ROUND_S)
    if _behind:
        log.warning("inbox: %s mailboxes checked in %ss and more are waiting; add a background process", len(counts), ROUND_S)
    return sum(counts)


async def _check_mail_triggers() -> int:
    from app.automations.triggers import check_mail

    try:
        return await check_mail(SessionLocal)
    except Exception:  # noqa: BLE001 - triggers must not stop inbox sync
        log.exception("mail triggers failed")
        return 0


async def inbox_loop() -> None:
    await asyncio.sleep(30)
    while True:
        try:
            count = await check_due()
            if count:
                log.info("inbox worker stored %s new messages", count)
            if await _check_mail_triggers():
                from app.jobs.worker import wake

                wake()
        except Exception:  # noqa: BLE001
            log.exception("inbox worker tick failed")
        await _wait_for_next_check()


async def start_inbox_worker() -> asyncio.Task:
    return asyncio.create_task(inbox_loop(), name="inbox-sync")
