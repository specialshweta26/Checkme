"""The morning briefing (docs/GOALS.md "Morning briefing"): once a day at the user's local morning.

Four buckets, each line built straight from a stored record (a job, an inbox card, a note, a calendar event), with
no model writing text, so nothing in it can be invented:

- **Highlights:** background work that finished, what the background loop noticed, watches that fired.
- **Action items:** plans waiting to be started, jobs waiting for an answer or an approval, mail that needs a reply,
  board cards waiting for the user's OK.
- **Mentions:** mail from key contacts, urgent mail, and mail about something the user promised.
- **FYI:** the next 24 hours of calendar, work that failed, and how much other mail came in.

A quiet day gets one line. The briefing is shown on the Daily Digest; with the channel setting on it is also sent to the
user's linked WhatsApp (held until the user next writes, if WhatsApp's 24-hour window is closed).

Settings live in ``loop_states.settings``: ``briefing`` (on by default), ``briefing_time`` ("07:30", local),
``briefing_channel`` (off by default) and ``briefed_on`` (the last local date it ran).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AgentJob, Automation, BoardCard, ChannelLink, InboxItem, LoopNote, LoopState, User

log = logging.getLogger(__name__)

BUCKETS = ("highlights", "actions", "mentions", "fyi")
TITLES = {"highlights": "Highlights", "actions": "Action items", "mentions": "Mentions", "fyi": "FYI"}
PER_BUCKET = 5
DEFAULT_TIME = "07:30"
LATEST_HOURS = 4  # a briefing missed by more than this (the worker was down) waits for tomorrow
QUIET = "Quiet morning: nothing new since yesterday."
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _clip(text, n: int) -> str:
    out = " ".join(str(text or "").split())
    return out if len(out) <= n else out[: n - 1] + "…"


def zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz or "Asia/Kolkata")
    except Exception:  # noqa: BLE001
        return ZoneInfo("Asia/Kolkata")


def clean_time(value: str) -> str:
    m = _TIME.match(str(value or "").strip())
    if not m:
        raise ValueError("Pick a time like 07:30.")
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def settings_of(state: LoopState | None) -> dict:
    raw = dict((state.settings if state is not None else None) or {})
    return {
        "on": raw.get("briefing", True) is not False,
        "time": raw.get("briefing_time") or DEFAULT_TIME,
        "channel": bool(raw.get("briefing_channel", False)),
        "briefed_on": raw.get("briefed_on") or "",
    }


def is_due(settings: dict, tz: str, now: datetime) -> bool:
    """On, not yet run today (local), and between the chosen time and a few hours after it."""
    if not settings.get("on"):
        return False
    local = now.astimezone(zone(tz))
    if settings.get("briefed_on") == local.date().isoformat():
        return False
    hh, mm = (int(x) for x in clean_time(settings.get("time") or DEFAULT_TIME).split(":"))
    start = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return start <= local < start + timedelta(hours=LATEST_HOURS)


def _line(text: str, href: str = "") -> dict:
    return {"text": text, "href": href}


def _cap(lines: list[dict], noun: str) -> list[dict]:
    if len(lines) <= PER_BUCKET:
        return lines
    return [*lines[:PER_BUCKET], _line(f"…and {len(lines) - PER_BUCKET} more {noun}")]


async def gather(db: AsyncSession, user: User, since: datetime, now: datetime, calendar: Callable | None = None) -> dict:
    """The four buckets from stored records since ``since``. Every line comes from one record."""
    jobs_done = (
        await db.execute(
            select(AgentJob).where(AgentJob.user_id == user.id, AgentJob.parent_id.is_(None), AgentJob.finished_at > since,
                                   AgentJob.status.in_(("done", "failed"))).order_by(AgentJob.finished_at.desc()).limit(20)
        )
    ).scalars().all()  # fmt: skip
    waiting = (
        await db.execute(
            select(AgentJob).where(AgentJob.user_id == user.id, AgentJob.parent_id.is_(None),
                                   AgentJob.status.in_(("planned", "waiting_approval", "waiting_input")))
            .order_by(AgentJob.updated_at.desc()).limit(20)
        )
    ).scalars().all()  # fmt: skip
    notes = (
        await db.execute(
            select(LoopNote).where(LoopNote.user_id == user.id, LoopNote.kind == "note", LoopNote.created_at > since,
                                   LoopNote.status != "dismissed").order_by(LoopNote.created_at.desc()).limit(20)
        )
    ).scalars().all()  # fmt: skip
    mail = (
        await db.execute(
            select(InboxItem).where(InboxItem.user_id == user.id, InboxItem.created_at > since).order_by(InboxItem.created_at.desc()).limit(60)
        )
    ).scalars().all()  # fmt: skip
    cards = (
        await db.execute(
            select(BoardCard).where(BoardCard.user_id == user.id, BoardCard.status == "awaiting_approval").order_by(BoardCard.updated_at.desc()).limit(20)
        )
    ).scalars().all()  # fmt: skip
    watches = (
        await db.execute(select(Automation).where(Automation.user_id == user.id, Automation.trigger_type.in_(("page", "inbox"))))
    ).scalars().all()

    highlights = [_line(f"Finished: {_clip(j.title, 120)}", "/runs") for j in jobs_done if j.status == "done"]
    highlights += [_line(_clip(n.text, 200), "/digest") for n in notes]
    for w in watches:
        changed = (w.state or {}).get("changed_at")
        try:
            when = datetime.fromisoformat(changed) if changed else None
        except ValueError:
            when = None
        if when is not None and when > since:
            highlights.append(_line(f"Watch fired: {_clip(w.name, 100)}", "/routines"))

    actions = []
    for j in waiting:
        what = {"planned": "Plan waiting for your OK", "waiting_approval": "Needs your approval", "waiting_input": "Has a question"}[j.status]
        actions.append(_line(f"{what}: {_clip(j.title, 120)}", "/needs?show=approvals"))
    mentions_ids = set()
    mentions = []
    for m in mail:
        if m.alert_reason and m.alert_state in ("", "new"):
            from app.inbox.alerts import LABELS

            mentions_ids.add(m.id)
            mentions.append(_line(f"{_clip(m.sender, 60)}: {_clip(m.subject, 120)} ({LABELS.get(m.alert_reason, 'Needs a reply')})", "/inbox"))
    for m in mail:
        if m.id not in mentions_ids and m.status == "pending" and (m.classification or "") in ("reply", "respond"):
            actions.append(_line(f"Reply to {_clip(m.sender, 60)}: {_clip(m.subject, 120)}", "/inbox"))
    actions += [_line(f"Board card needs your OK: {_clip(c.title, 120)}", f"/chat?c={c.session_id}") for c in cards]

    fyi = []
    if calendar is not None:
        try:
            for e in list(await calendar(db, user, now))[:PER_BUCKET]:
                if e.get("title"):
                    fyi.append(_line(f"{_clip(e.get('start'), 40)} · {_clip(e.get('title'), 100)}".strip(" ·")))
        except Exception:  # noqa: BLE001 - the calendar is optional
            log.info("briefing: calendar skipped", exc_info=True)
    fyi += [_line(f"Didn't finish: {_clip(j.title, 120)}", "/runs") for j in jobs_done if j.status == "failed"]
    other = len([m for m in mail if m.id not in mentions_ids])
    if other:
        fyi.append(_line(f"{other} other email{'s' if other != 1 else ''} came in", "/inbox"))

    return {
        "highlights": _cap(highlights, "highlights"),
        "actions": _cap(actions, "items"),
        "mentions": _cap(mentions, "mentions"),
        "fyi": _cap(fyi, "items"),
    }


def quiet(buckets: dict) -> bool:
    return not any(buckets.get(b) for b in BUCKETS)


def greeting(user: User, now: datetime) -> str:
    local = now.astimezone(zone(user.timezone or ""))
    first = ((user.display_name or "").strip() or (user.email or "").split("@")[0]).split()
    name = first[0] if first else ""
    hello = "Good morning" if local.hour < 12 else ("Good afternoon" if local.hour < 17 else "Good evening")
    return f"{hello}{', ' + name if name else ''}. Here's your {local.strftime('%A')} briefing."


def as_text(user: User, now: datetime, buckets: dict) -> str:
    """The briefing as plain text (for WhatsApp)."""
    if quiet(buckets):
        return f"{greeting(user, now).split('.')[0]}. {QUIET}"
    parts = [greeting(user, now)]
    for b in BUCKETS:
        lines = buckets.get(b) or []
        if lines:
            parts.append(f"*{TITLES[b]}*\n" + "\n".join(f"• {line['text']}" for line in lines))
    return "\n\n".join(parts)


async def latest(db: AsyncSession, user_id) -> LoopNote | None:
    return (
        await db.execute(
            select(LoopNote).where(LoopNote.user_id == user_id, LoopNote.kind == "briefing").order_by(LoopNote.created_at.desc()).limit(1)
        )
    ).scalar_one_or_none()


async def make(db: AsyncSession, user: User, now: datetime, calendar: Callable | None = None) -> LoopNote:
    """Write a briefing now (does not send it). Covers the time since the last briefing, at most 24 hours."""
    prev = await latest(db, user.id)
    since = now - timedelta(hours=24)
    if prev is not None and prev.created_at and prev.created_at > since:
        since = prev.created_at
    buckets = await gather(db, user, since, now, calendar)
    local = now.astimezone(zone(user.timezone or ""))
    note = LoopNote(user_id=user.id, kind="briefing", text=QUIET if quiet(buckets) else greeting(user, now),
                    data={"buckets": buckets, "date": local.date().isoformat(), "since": since.isoformat(), "quiet": quiet(buckets)})  # fmt: skip
    db.add(note)
    await db.commit()
    await db.refresh(note)
    return note


async def send(db: AsyncSession, user: User, note: LoopNote, now: datetime) -> str:
    """Send to the user's most recently used WhatsApp link. Returns sent | queued | failed | none."""
    from app.channels import service as channels

    link = (
        await db.execute(
            select(ChannelLink).where(ChannelLink.user_id == user.id).order_by(ChannelLink.last_inbound_at.desc().nullslast()).limit(1)
        )
    ).scalar_one_or_none()
    if link is None:
        return "none"
    text = as_text(user, now, (note.data or {}).get("buckets") or {})
    out = await channels.deliver(db, link, channels.text_parts(text), notify="Your morning briefing is ready.")
    await db.commit()
    return out


async def run_due(session_factory: Callable, now: datetime | None = None, calendar: Callable | None = None) -> int:
    """Brief every user whose local morning it is. A row lock on the user's loop state makes it once a day."""
    now = now or datetime.now(timezone.utc)
    async with session_factory() as db:
        rows = (await db.execute(select(LoopState.user_id, LoopState.settings))).all()
        users = {u.id: u.timezone for u in (await db.execute(select(User).where(User.id.in_([r[0] for r in rows])))).scalars()} if rows else {}
    made = 0
    for user_id, raw in rows:
        tz = users.get(user_id) or ""
        try:
            if not is_due(settings_of(LoopState(settings=raw)), tz, now):
                continue
        except ValueError:
            continue
        try:
            async with session_factory() as db:
                state = (await db.execute(select(LoopState).where(LoopState.user_id == user_id).with_for_update())).scalar_one_or_none()
                user = await db.get(User, user_id)
                if state is None or user is None or not is_due(settings_of(state), user.timezone or "", now):
                    await db.rollback()
                    continue
                local_day = now.astimezone(zone(user.timezone or "")).date().isoformat()
                state.settings = {**(state.settings or {}), "briefed_on": local_day}
                note = await make(db, user, now, calendar)  # commits, which also releases the lock
                made += 1
                if settings_of(state)["channel"]:
                    try:
                        note.data = {**(note.data or {}), "sent": await send(db, user, note, now)}
                        await db.commit()
                    except Exception:  # noqa: BLE001 - the briefing is still on the Daily Digest
                        log.warning("briefing send failed for %s", user_id, exc_info=True)
        except Exception:  # noqa: BLE001 - one user must not stop the others
            log.exception("briefing for %s failed", user_id)
    return made


async def save_settings(db: AsyncSession, user_id, *, on: bool | None = None, time: str | None = None, channel: bool | None = None) -> dict:
    await db.execute(pg_insert(LoopState).values(user_id=user_id, enabled=True, settings={}, ticks=0, error="")
                     .on_conflict_do_nothing(index_elements=["user_id"]))  # fmt: skip
    state = (await db.execute(select(LoopState).where(LoopState.user_id == user_id).with_for_update())).scalar_one()
    raw = dict(state.settings or {})
    if on is not None:
        raw["briefing"] = bool(on)
    if time is not None:
        raw["briefing_time"] = clean_time(time)
    if channel is not None:
        raw["briefing_channel"] = bool(channel)
    state.settings = raw
    await db.commit()
    return settings_of(state)


def serialize(note: LoopNote | None) -> dict | None:
    if note is None:
        return None
    data = note.data or {}
    return {
        "id": note.id,
        "date": data.get("date"),
        "greeting": note.text,
        "quiet": bool(data.get("quiet")),
        "buckets": {b: (data.get("buckets") or {}).get(b) or [] for b in BUCKETS},
        "titles": TITLES,
        "sent": data.get("sent") or "",
        "created_at": note.created_at.isoformat() if note.created_at else None,
    }


async def has_channel(db: AsyncSession, user_id) -> bool:
    return bool((await db.execute(select(func.count()).select_from(ChannelLink).where(ChannelLink.user_id == user_id))).scalar_one())
