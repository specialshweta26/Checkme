"""What to nudge about (docs/NUDGES.md "Kinds"). Each collector reads stored records (or the calendar) and returns
candidates; ``engine.scan`` turns them into rows with ``service.add``, which makes each key once. No model is called,
and every line is built from one record, so nothing in a nudge is invented.

A candidate is a dict with the keyword arguments of ``service.add`` (kind, key, title, body, href, action, due_at,
notify_at, expires_at, source).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AdminItem, AgentJob, BoardCard, Commitment, ConversationGoal, Goal, InboxItem, LoopNote, User
from app.nudges.service import clip, zone

log = logging.getLogger(__name__)

SOON = timedelta(hours=24)  # a commitment is "coming due" a day ahead
BILL_SOON = timedelta(days=3)
OVERDUE_FOR = timedelta(days=3)  # older overdue items are left to the briefing, not nudged on a first scan
STALL = timedelta(days=7)
WAITING = timedelta(minutes=30)  # work waiting this long for the user gets a nudge
WAITING_MAX = timedelta(days=3)
MEETING_HORIZON = timedelta(hours=2)
PER_KIND = 5


def when_text(at: datetime, tz: str, now: datetime) -> str:
    """'today 5:30 PM', 'tomorrow 9:00 AM' or 'Mon 22 Dec, 9:00 AM', in the user's time."""
    local, today = at.astimezone(zone(tz)), now.astimezone(zone(tz)).date()
    clock = local.strftime("%I:%M %p").lstrip("0")
    if local.date() == today:
        return f"today {clock}"
    if local.date() == today + timedelta(days=1):
        return f"tomorrow {clock}"
    return f"{local.strftime('%a %d %b')}, {clock}"


def _stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M")


async def _mail_href(db: AsyncSession, user_id, message_id: str) -> str:
    if not message_id:
        return ""
    row = (
        await db.execute(select(InboxItem.id).where(InboxItem.user_id == user_id, InboxItem.message_id == message_id).limit(1))
    ).scalar_one_or_none()
    return f"/inbox?mail={row}" if row else ""


# ---------------------------------------------------------------- commitments and bills


async def commitments(db: AsyncSession, user: User, now: datetime) -> list[dict]:
    rows = (
        await db.execute(
            select(Commitment).where(
                Commitment.user_id == user.id, Commitment.status == "open", Commitment.due_at.is_not(None),
                Commitment.due_at > now - OVERDUE_FOR, Commitment.due_at <= now + SOON,
            ).order_by(Commitment.due_at.asc()).limit(PER_KIND * 2)
        )
    ).scalars().all()  # fmt: skip
    out = []
    tz = user.timezone or ""
    for c in rows:
        who = f" You promised {clip(c.counterparty, 80)}." if c.counterparty else ""
        href = await _mail_href(db, user.id, c.message_id) or "/digest"
        base = {"kind": "commitment", "href": href, "action": "Open" if href == "/digest" else "Open the email",
                "due_at": c.due_at, "source": {"commitment_id": c.id}}  # fmt: skip
        if c.due_at > now:
            out.append({**base, "key": f"commitment:{c.id}:soon:{_stamp(c.due_at)}", "title": f"Due {when_text(c.due_at, tz, now)}: {clip(c.text, 160)}",
                        "body": f"A commitment is coming due.{who}"})  # fmt: skip
        else:
            out.append({**base, "key": f"commitment:{c.id}:overdue:{_stamp(c.due_at)}", "title": f"Overdue: {clip(c.text, 170)}",
                        "body": f"It was due {when_text(c.due_at, tz, now)}.{who} Mark it done, or snooze it."})  # fmt: skip
    return out[:PER_KIND]


async def bills(db: AsyncSession, user: User, now: datetime) -> list[dict]:
    rows = (
        await db.execute(
            select(AdminItem).where(AdminItem.user_id == user.id, AdminItem.due_at.is_not(None), AdminItem.due_at > now,
                                    AdminItem.due_at <= now + BILL_SOON, AdminItem.kind.in_(("bill", "invoice", "subscription")),
                                    ~AdminItem.notes.contains("[paid/done]"))
            .order_by(AdminItem.due_at.asc()).limit(PER_KIND)
        )
    ).scalars().all()  # fmt: skip
    out = []
    for b in rows:
        what = "Renews" if b.kind == "subscription" else "Due"
        amount = f" ({clip(b.amount, 30)})" if b.amount else ""
        href = await _mail_href(db, user.id, b.message_id) or "/digest"
        out.append({
            "kind": "bill", "key": f"bill:{b.id}:soon:{_stamp(b.due_at)}", "due_at": b.due_at, "href": href,
            "action": "Open the email" if href != "/digest" else "Open",
            "title": f"{what} {when_text(b.due_at, user.timezone or '', now)}: {clip(b.vendor or b.kind, 80)}{amount}",
            "body": clip(b.notes, 200) if b.notes else f"A {b.kind} from your mail is coming due.", "source": {"admin_item_id": b.id},
        })  # fmt: skip
    return out


# ---------------------------------------------------------------- calendar


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:60]


def meetings(events: list[dict], user: User, settings: dict, now: datetime) -> list[dict]:
    """From calendar events (``app.meetings.service.upcoming``): "starts in 10 minutes" for each meeting, and
    "prepare the brief" ahead of meetings with other people. Created ahead with a later ``notify_at``; a meeting
    that moves gets a new key, and ``engine`` expires the old one."""
    out = []
    tz = user.timezone or ""
    lead = timedelta(minutes=settings.get("meeting_lead") or 10)
    brief_lead = timedelta(minutes=settings.get("brief_lead") or 60)
    for e in events:
        if e.get("all_day"):
            continue
        start = _parse(e.get("start_iso"))
        if start is None or start <= now:
            continue
        title = clip(e.get("title") or "Meeting", 140)
        ident = str(e.get("event_id") or "") or _slug(title)
        people = [p for p in (e.get("attendees") or []) if p][:3]
        count = int(e.get("attendee_count") or len(e.get("attendees") or []))
        with_text = f" with {', '.join(clip(p, 40) for p in people)}{' and others' if count > len(people) else ''}" if people else ""
        join = str(e.get("join_url") or "")
        src = {"event_id": ident, "calendar": e.get("calendar") or "", "start": start.isoformat()}
        if start - now <= max(lead, MEETING_HORIZON):
            out.append({
                "kind": "meeting", "key": f"meeting:{ident}:{_stamp(start)}", "due_at": start,
                "notify_at": max(now, start - lead), "expires_at": start + timedelta(minutes=5),
                "title": f"{title} starts {when_text(start, tz, now)}",
                "body": f"In {int(lead.total_seconds() // 60)} minutes{with_text}." + (" The call link is ready." if join else ""),
                "href": join if join.startswith("https://") else "/meetings", "action": "Join" if join.startswith("https://") else "Open",
                "source": src,
            })  # fmt: skip
        if count >= 2 and start - now <= brief_lead + timedelta(minutes=10):
            out.append({
                "kind": "brief", "key": f"brief:{ident}:{_stamp(start)}", "due_at": start,
                "notify_at": max(now, start - brief_lead), "expires_at": start,
                "title": f"Prepare the brief for {title}",
                "body": f"It starts {when_text(start, tz, now)}{with_text}. Lumio can write a brief from your mail and notes.",
                "href": "/meetings", "action": "Prepare brief", "source": src,
            })  # fmt: skip
    return out


# ---------------------------------------------------------------- goals and waiting work


def _week(now: datetime, tz: str) -> str:
    y, w, _ = now.astimezone(zone(tz)).isocalendar()
    return f"{y}-W{w:02d}"


async def goals(db: AsyncSession, user: User, now: datetime) -> list[dict]:
    """Active goals with nothing noted for a week get one check-in a week; a conversation goal paused by its budget
    gets one nudge."""
    out = []
    rows = (
        await db.execute(
            select(Goal).where(Goal.user_id == user.id, Goal.status == "active", Goal.created_at <= now - STALL,
                               Goal.updated_at <= now - STALL)
        )
    ).scalars().all()  # fmt: skip
    if rows:
        recent = set(
            (
                await db.execute(
                    select(LoopNote.goal_id).where(LoopNote.user_id == user.id, LoopNote.goal_id != "", LoopNote.created_at > now - STALL)
                )
            ).scalars().all()
        )
        for g in rows:
            if g.short_id in recent:
                continue
            days = max(7, (now - (g.updated_at or g.created_at)).days)
            out.append({
                "kind": "goal", "key": f"goal:{g.id}:checkin:{_week(now, user.timezone or '')}",
                "title": f"Check in on your goal: {clip(g.text, 150)}",
                "body": f"Nothing has moved on it for {days} days. Is it still on, or should it change?",
                "href": "/digest#goals", "action": "Check in", "source": {"goal_id": g.short_id},
            })  # fmt: skip
    paused = (
        await db.execute(
            select(ConversationGoal).where(ConversationGoal.user_id == user.id, ConversationGoal.status == "budget_limited",
                                           ConversationGoal.updated_at > now - WAITING_MAX)
        )
    ).scalars().all()  # fmt: skip
    for cg in paused:
        out.append({
            "kind": "goal", "key": f"cgoal:{cg.session_id}:budget:{_stamp(cg.updated_at or now)}",
            "title": f"Paused, budget reached: {clip(cg.objective, 150)}",
            "body": "This conversation's goal used up its token budget. Raise the budget to go on, or wrap it up.",
            "href": f"/chat?conversation={cg.session_id}", "action": "Open the chat", "source": {"session_id": str(cg.session_id)},
        })  # fmt: skip
    return out[:PER_KIND]


async def waiting_work(db: AsyncSession, user: User, now: datetime) -> list[dict]:
    """Background work stuck on the user (an approval, a question), and board cards waiting for their OK."""
    jobs = (
        await db.execute(
            select(AgentJob).where(
                AgentJob.user_id == user.id, AgentJob.parent_id.is_(None),
                AgentJob.status.in_(("waiting_approval", "waiting_input")),
                AgentJob.updated_at <= now - WAITING, AgentJob.updated_at > now - WAITING_MAX,
            ).order_by(AgentJob.updated_at.asc()).limit(PER_KIND)
        )
    ).scalars().all()  # fmt: skip
    out = []
    for j in jobs:
        asks = j.status == "waiting_input"
        out.append({
            "kind": "task", "key": f"job:{j.id}:{j.status}",
            "title": f"{'Lumio has a question' if asks else 'Waiting for your OK'}: {clip(j.title, 150)}",
            "body": "This background work is paused until you answer." if asks else "This background work is paused until you approve or decline.",
            "href": "/approvals", "action": "Answer" if asks else "Review", "source": {"job_id": str(j.id)},
        })  # fmt: skip
    cards = (
        await db.execute(
            select(BoardCard).where(BoardCard.user_id == user.id, BoardCard.status == "awaiting_approval",
                                    BoardCard.updated_at <= now - WAITING, BoardCard.updated_at > now - WAITING_MAX).limit(PER_KIND)
        )
    ).scalars().all()  # fmt: skip
    for c in cards:
        out.append({
            "kind": "task", "key": f"card:{c.id}:awaiting:{_stamp(c.updated_at or now)}",
            "title": f"Card waiting for your OK: {clip(c.title, 150)}",
            "body": "A task on a conversation's board is waiting for you before the agent goes on.",
            "href": f"/chat?conversation={c.session_id}", "action": "Open the board", "source": {"card_id": c.id},
        })  # fmt: skip
    return out[:PER_KIND]

