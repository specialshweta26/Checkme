"""The nudge engine (docs/NUDGES.md "Engine"): a worker loop, safe with any number of workers.

Every minute:

1. **Scan.** For each signed-in user whose scan is due (every 5 minutes; the calendar every 10), take the user's lease
   with one atomic UPDATE, run the collectors, and ``service.add`` each candidate. The unique ``(user_id, dedupe_key)``
   makes a nudge once, however many workers scan. Meetings that moved or were cancelled lose their pending nudges.
2. **Send.** Pending nudges whose ``notify_at`` has come are claimed with ``FOR UPDATE SKIP LOCKED`` and become
   ``sent``: they show in the app's notification bell and on the Daily Digest. Each is marked for a push now, or when the user's
   quiet hours end (reminders the user set themselves ignore quiet hours: they picked the time).
3. **Push.** Nudges due a push are claimed the same way and marked ``done`` *before* anything is sent, so a push goes
   out at most once even if a worker dies halfway. A push goes to the Lumio desktop app when it's online, and to the
   user's default messaging channel when one is set (docs/CHANNELS.md). At most ``MAX_PUSH_PER_HOUR`` per user; the
   rest stay in the app. A nudge that expired (the meeting began) or that the user already saw or closed isn't pushed.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.drain import drain
from app.models import AuthSession, Nudge, NudgeState, User
from app.nudges import collect
from app.nudges import service as nudges

log = logging.getLogger(__name__)

TICK_S = 60
SCAN_EVERY = timedelta(minutes=5)
CALENDAR_EVERY = timedelta(minutes=10)
CALENDAR_TIMEOUT_S = 25.0
LEASE = timedelta(minutes=4)
SCAN_FOR_S = 50
SEND_BATCH = 100
PUSH_BATCH = 50
PUSH_PARALLEL = 10
MAX_BATCHES = 200  # per pass, so one pass always ends
MAX_PUSH_PER_HOUR = 6
CALENDAR_KINDS = ("meeting", "brief")

Calendar = Callable[[AsyncSession, User, int], Awaitable[tuple[list[dict], bool]]]


async def read_calendar(db: AsyncSession, user: User, hours: int) -> tuple[list[dict], bool]:
    """Events from every connected calendar (``app.meetings.service.upcoming``), and whether every read worked."""
    from app.meetings import service as meetings

    events, connected, sources = await asyncio.wait_for(meetings.upcoming(db, user, hours=hours), CALENDAR_TIMEOUT_S)
    return events, bool(connected) and all(s.get("ok") for s in sources)


# ---------------------------------------------------------------- scan


def _live_session(now: datetime):
    return exists().where(AuthSession.user_id == NudgeState.user_id, AuthSession.revoked.is_(False), AuthSession.expires_at > now)


async def ensure_states(db: AsyncSession, now: datetime) -> None:
    """Every signed-in user gets a nudge state (nudges on by default)."""
    users = (
        await db.execute(
            select(AuthSession.user_id).where(AuthSession.revoked.is_(False), AuthSession.expires_at > now)
            .where(~exists().where(NudgeState.user_id == AuthSession.user_id)).distinct().limit(500)
        )
    ).scalars().all()  # fmt: skip
    if users:
        await db.execute(pg_insert(NudgeState).values([{"user_id": u, "settings": {}, "error": ""} for u in users])
                         .on_conflict_do_nothing(index_elements=["user_id"]))  # fmt: skip
    await db.commit()


async def claim_due(db: AsyncSession, now: datetime, limit: int) -> list:
    """Take the scan lease of up to ``limit`` people whose scan is due, longest-waiting first. Rows another process is
    taking are skipped, so each process added looks after different people."""
    ids = (
        await db.execute(
            select(NudgeState.user_id).where(
                or_(NudgeState.scanned_at.is_(None), NudgeState.scanned_at <= now - SCAN_EVERY),
                or_(NudgeState.lease_until.is_(None), NudgeState.lease_until < now),
                _live_session(now),
            ).order_by(NudgeState.scanned_at.asc().nullsfirst()).limit(limit).with_for_update(skip_locked=True)
        )
    ).scalars().all()  # fmt: skip
    if ids:
        await db.execute(update(NudgeState).where(NudgeState.user_id.in_(ids)).values(lease_until=now + LEASE))
    await db.commit()
    return list(ids)


async def claim(db: AsyncSession, user_id, now: datetime, force: bool = False) -> bool:
    """Take the user's scan lease if the scan is due and nobody holds it. One UPDATE, so two workers can't both win."""
    await db.execute(pg_insert(NudgeState).values(user_id=user_id, settings={}, error="")
                     .on_conflict_do_nothing(index_elements=["user_id"]))  # fmt: skip
    conds = [NudgeState.user_id == user_id, or_(NudgeState.lease_until.is_(None), NudgeState.lease_until < now)]
    if not force:
        conds.append(or_(NudgeState.scanned_at.is_(None), NudgeState.scanned_at <= now - SCAN_EVERY))
    res = await db.execute(update(NudgeState).where(*conds).values(lease_until=now + LEASE).returning(NudgeState.user_id))
    got = res.scalar_one_or_none()
    await db.commit()
    return got is not None


async def scan_user(db: AsyncSession, user: User, now: datetime, calendar: Calendar | None = read_calendar, force: bool = False) -> int:
    """Collect and create this user's nudges (the caller holds the lease). Returns how many were made now."""
    state = await nudges.get_state(db, user.id)
    settings = nudges.settings_of(state)
    made = 0
    error = ""
    try:
        if settings["on"]:
            candidates: list[dict] = []
            for kind, fn in (("commitment", collect.commitments), ("bill", collect.bills), ("goal", collect.goals), ("task", collect.waiting_work)):
                if nudges.kind_on(settings, kind):
                    candidates += await fn(db, user, now)
            wants_calendar = any(nudges.kind_on(settings, k) for k in CALENDAR_KINDS)
            calendar_due = force or state.calendar_at is None or state.calendar_at <= now - CALENDAR_EVERY
            if calendar is not None and wants_calendar and calendar_due:
                hours = max(2, int(settings["brief_lead"] // 60) + 1)
                try:
                    events, complete = await calendar(db, user, hours)
                except Exception as exc:  # noqa: BLE001 - the calendar is optional
                    events, complete = [], False
                    log.info("nudges: calendar read failed for %s: %s", user.id, type(exc).__name__)
                found = [c for c in collect.meetings(events, user, settings, now) if nudges.kind_on(settings, c["kind"])]
                candidates += found
                if complete:
                    await _drop_moved(db, user.id, {c["key"] for c in found}, now, now + timedelta(hours=hours))
                state.calendar_at = now
            if nudges.kind_on(settings, "digest"):
                from app.digest.service import updates

                candidates += await updates(db, user, now, calendar)
            for c in candidates:
                if await nudges.add(db, user.id, **c):
                    made += 1
    except Exception as exc:  # noqa: BLE001 - recorded; the next scan tries again
        await db.rollback()
        error = f"{type(exc).__name__}: {exc}"[:300]
        log.warning("nudges: scan failed for %s: %s", user.id, error)
        state = await nudges.get_state(db, user.id)
    state.scanned_at, state.lease_until, state.error = now, None, error
    await db.commit()
    return made


async def _drop_moved(db: AsyncSession, user_id, keys: set[str], start: datetime, end: datetime) -> None:
    """Pending meeting nudges in the window just read whose meeting is gone or moved (its key wasn't found again)."""
    q = update(Nudge).where(
        Nudge.user_id == user_id, Nudge.status == "pending", Nudge.kind.in_(CALENDAR_KINDS),
        Nudge.due_at > start, Nudge.due_at <= end,
    )  # fmt: skip
    if keys:
        q = q.where(Nudge.dedupe_key.not_in(keys))
    await db.execute(q.values(status="expired", delivered={"skip": "moved or cancelled"}))


async def scan_due(session_factory: Callable, now: datetime, calendar: Calendar | None = read_calendar) -> int:
    """Scan everyone who is due, several at once, for up to SCAN_FOR_S; the next pass goes on from there."""
    from app.config import get_settings

    async with session_factory() as db:
        await ensure_states(db, now)

    async def take(n: int) -> list:
        async with session_factory() as db:
            return await claim_due(db, now, n)

    async def scan(user_id) -> int:
        try:
            async with session_factory() as db:
                user = await db.get(User, user_id)
                if user is None or user.suspended_at is not None:
                    await db.execute(update(NudgeState).where(NudgeState.user_id == user_id).values(scanned_at=now, lease_until=None))
                    await db.commit()
                    return 0
                return await scan_user(db, user, now, calendar)
        except Exception:  # noqa: BLE001 - one user must not stop the others
            log.exception("nudges: scan for %s failed", user_id)
            return 0

    made, late = await drain(take, scan, parallel=get_settings().nudge_parallel_users, for_s=SCAN_FOR_S)
    if late:
        log.warning("nudges: %s people scanned in %ss and more are waiting; add a background process", len(made), SCAN_FOR_S)
    return sum(made)


# ---------------------------------------------------------------- send and push


async def _settings_for(db: AsyncSession, cache: dict, user_id) -> tuple[dict, str]:
    if user_id not in cache:
        state = await db.get(NudgeState, user_id)
        user = await db.get(User, user_id)
        cache[user_id] = (nudges.settings_of(state), (user.timezone if user else "") or "")
    return cache[user_id]


async def send_due(session_factory: Callable, now: datetime) -> int:
    """Pending nudges whose time has come become visible in the app and are marked for a push."""
    total = 0
    for _ in range(MAX_BATCHES):
        found, sent = await _send_batch(session_factory, now)
        total += sent
        if found < SEND_BATCH:
            break
    return total


async def _send_batch(session_factory: Callable, now: datetime) -> tuple[int, int]:
    sent = 0
    async with session_factory() as db:
        rows = (
            await db.execute(
                select(Nudge).where(Nudge.status == "pending", Nudge.notify_at <= now).order_by(Nudge.notify_at.asc())
                .limit(SEND_BATCH).with_for_update(skip_locked=True)
            )
        ).scalars().all()  # fmt: skip
        cache: dict = {}
        for n in rows:
            settings, tz = await _settings_for(db, cache, n.user_id)
            if n.expires_at is not None and n.expires_at <= now:
                n.status, n.delivered = "expired", {**(n.delivered or {}), "skip": "too late"}
                continue
            if not nudges.kind_on(settings, n.kind):
                n.status, n.delivered = "expired", {**(n.delivered or {}), "skip": "turned off"}
                continue
            n.status, n.sent_at, n.seen = "sent", now, False
            if n.kind == "reminder" or (n.source or {}).get("any_hour") or not nudges.in_quiet(settings, tz, now):
                n.push_state, n.push_at = "due", now
            else:
                n.push_state, n.push_at = "held", nudges.quiet_ends(settings, tz, now)
            sent += 1
        await db.commit()
    return len(rows), sent


def push_text(n: Nudge) -> str:
    from app.config import get_settings

    link = nudges.open_href(n) if n.href else ""
    if link.startswith("/"):
        link = (get_settings().public_web_url or "").rstrip("/") + link
    if (n.source or {}).get("checkin"):
        lines = [n.body]  # already written as a message to the user
    else:
        lines = [f"Lumio reminder: {n.title}"]
        if n.body:
            lines.append(n.body)
    if link:
        lines.append(f"{n.action or 'Open'}: {link}")
    return "\n".join(lines)


async def push_one(db: AsyncSession, n: Nudge, settings: dict) -> dict:
    """Send one nudge outside the app. Never raises; returns what each route did."""
    out: dict[str, Any] = {}
    if settings.get("desktop"):
        try:
            from app.desktop import agent as desktop

            if await desktop.is_online(n.user_id):
                await desktop.enqueue(n.user_id, "computer_notify", {"title": f"Lumio: {nudges.clip(n.title, 120)}", "text": nudges.clip(n.body, 200)})
                out["desktop"] = "sent"
            else:
                out["desktop"] = "offline"
        except Exception as exc:  # noqa: BLE001
            out["desktop"] = "failed"
            log.info("nudges: desktop push failed: %s", type(exc).__name__)
    if settings.get("web"):
        from app.nudges import webpush

        out["web"] = await webpush.send_user(db, n.user_id, {
            "title": n.title, "body": n.body or "", "url": nudges.open_href(n), "tag": f"nudge-{n.id}",
        }, phones_only=out.get("desktop") == "sent")
    if settings.get("channel"):
        from app.channels.service import notify_user

        out["channel"] = await notify_user(db, n.user_id, push_text(n), notify=nudges.clip(f"Lumio reminder: {n.title}", 200))
    return out


async def push_due(session_factory: Callable, now: datetime) -> int:
    """Push nudges whose push time has come. Marked done before sending: at most once."""
    total = 0
    for _ in range(MAX_BATCHES):
        found, pushed = await _push_batch(session_factory, now)
        total += pushed
        if found < PUSH_BATCH:
            break
    return total


async def _push_batch(session_factory: Callable, now: datetime) -> tuple[int, int]:
    claimed: list[tuple[int, dict]] = []
    async with session_factory() as db:
        rows = (
            await db.execute(
                select(Nudge).where(Nudge.push_state.in_(("due", "held")), Nudge.push_at <= now).order_by(Nudge.push_at.asc())
                .limit(PUSH_BATCH).with_for_update(skip_locked=True)
            )
        ).scalars().all()  # fmt: skip
        cache: dict = {}
        counts: dict = {}
        for n in rows:
            settings, _ = await _settings_for(db, cache, n.user_id)
            why = ""
            if n.status != "sent":
                why = "closed"
            elif n.seen and n.push_state == "held":
                why = "seen in the app"
            elif n.expires_at is not None and n.expires_at <= now:
                why = "too late"
            elif not (settings.get("desktop") or settings.get("channel") or settings.get("web")):
                why = "pushes off"
            else:
                if n.user_id not in counts:
                    counts[n.user_id] = (
                        await db.execute(select(func.count()).select_from(Nudge).where(
                            Nudge.user_id == n.user_id, Nudge.push_state == "done", Nudge.pushed_at > now - timedelta(hours=1)))
                    ).scalar_one()  # fmt: skip
                if counts[n.user_id] >= MAX_PUSH_PER_HOUR:
                    why = "hourly limit"
                else:
                    counts[n.user_id] += 1
            if why:
                n.push_state, n.delivered = "skipped", {**(n.delivered or {}), "skip": why}
            else:
                n.push_state, n.pushed_at = "done", now
                claimed.append((n.id, settings))
        await db.commit()
    slots = asyncio.Semaphore(PUSH_PARALLEL)

    async def push(nudge_id: int, settings: dict) -> None:
        try:
            async with slots, session_factory() as db:
                n = await db.get(Nudge, nudge_id)
                result = await push_one(db, n, settings)
                await db.execute(update(Nudge).where(Nudge.id == nudge_id).values(delivered={**(n.delivered or {}), **result}))
                await db.commit()
        except Exception:  # noqa: BLE001
            log.warning("nudges: push %s failed", nudge_id, exc_info=True)

    await asyncio.gather(*(push(*c) for c in claimed))
    return len(rows), len(claimed)


async def run_once(session_factory: Callable, now: datetime | None = None, calendar: Calendar | None = read_calendar) -> dict:
    now = now or nudges.now_utc()
    made = await scan_due(session_factory, now, calendar)
    sent = await send_due(session_factory, now)
    pushed = await push_due(session_factory, now)
    return {"made": made, "sent": sent, "pushed": pushed}


async def check_now(db: AsyncSession, session_factory: Callable, user: User) -> dict:
    """The user's "Check now": scan this user at once (calendar included), then send what is due."""
    now = nudges.now_utc()
    if not await claim(db, user.id, now, force=True):
        return {"made": 0, "busy": True}
    made = await scan_user(db, user, now, read_calendar, force=True)
    sent = await send_due(session_factory, now)
    pushed = await push_due(session_factory, now)
    return {"made": made, "sent": sent, "pushed": pushed}


async def _every_tick(name: str, work: Callable[[Any], Awaitable[Any]]) -> None:
    from app.db import SessionLocal

    await asyncio.sleep(15)
    while True:
        try:
            await work(SessionLocal)
        except Exception:  # noqa: BLE001
            log.exception("nudges: %s failed", name)
        await asyncio.sleep(TICK_S)


async def _scan_pass(session_factory: Callable) -> None:
    await scan_due(session_factory, nudges.now_utc())


async def _deliver_pass(session_factory: Callable) -> None:
    await send_due(session_factory, nudges.now_utc())
    await push_due(session_factory, nudges.now_utc())


async def loop() -> None:
    """Two loops: looking for new reminders can take a while, and one that is due must not wait for it."""
    await asyncio.gather(_every_tick("scan", _scan_pass), _every_tick("delivery", _deliver_pass))


async def start_nudges() -> asyncio.Task:
    return asyncio.create_task(loop(), name="nudges")
