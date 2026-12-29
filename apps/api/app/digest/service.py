"""The Daily Digest (docs/DIGEST.md): one page that says what's next, what needs the user, what got done and what will
run by itself. Every line comes from one stored record or calendar event; no model writes any of it, so nothing on the
page can be invented and opening it costs nothing.

``updates`` is what keeps the user in the loop between visits: a nudge in the morning with the day ahead, and one in the
evening with how the day went and what tomorrow starts with (app/nudges sends them, quiet hours respected).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from typing import Any, Callable

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.inbox.alerts import NOT_OWN
from app.models import AdminItem, AgentJob, Commitment, InboxItem, LoopState, Nudge, User, Workflow, WorkflowRun
from app.nudges.service import clip, zone

log = logging.getLogger(__name__)

DUE_AHEAD = timedelta(days=7)
OVERDUE_FOR = timedelta(days=14)
UNDATED_FOR = timedelta(days=7)  # a promise with no date stays on the list this long
MAX_TODO = 30
WAITING_JOBS = ("planned", "waiting_approval", "waiting_input")
PAID = "[paid/done]"
EVENING = (18, 30)
EVENING_HOURS = 3
MORNING_HOURS = 3


def day_start(now: datetime, tz: str) -> datetime:
    return now.astimezone(zone(tz)).replace(hour=0, minute=0, second=0, microsecond=0)


# ---------------------------------------------------------------- what needs the user


def _open_commitments(user_id, now: datetime):
    return select(Commitment).where(
        Commitment.user_id == user_id, Commitment.status == "open",
        or_((Commitment.due_at > now - OVERDUE_FOR) & (Commitment.due_at <= now + DUE_AHEAD),
            Commitment.due_at.is_(None) & (Commitment.created_at > now - UNDATED_FOR)),
    )  # fmt: skip


def _open_bills(user_id, now: datetime):
    return select(AdminItem).where(
        AdminItem.user_id == user_id, AdminItem.kind.in_(("bill", "invoice", "subscription")), ~AdminItem.notes.contains(PAID),
        AdminItem.due_at > now - OVERDUE_FOR, AdminItem.due_at <= now + DUE_AHEAD,
    )  # fmt: skip


async def _mail_ids(db: AsyncSession, user_id, message_ids: list[str]) -> dict[str, str]:
    if not message_ids:
        return {}
    rows = (await db.execute(select(InboxItem.message_id, InboxItem.id).where(InboxItem.user_id == user_id, InboxItem.message_id.in_(message_ids)))).all()
    return {m: str(i) for m, i in rows}


async def todo(db: AsyncSession, user: User, now: datetime, needs: list[dict]) -> list[dict]:
    """Things only the user can move on: answers and approvals first, then promises and bills, soonest first."""
    out = [
        {"id": n["id"], "kind": n["kind"], "title": n.get("work") or n["detail"],
         "detail": clip(f"{n['agent_name']} · {n['need']}", 200) if n.get("work") else n["agent_name"], "due_at": None, "overdue": False,
         "href": n["href"], "action": "Open", "done": ""}
        for n in needs if n.get("kind") == "job" or (n.get("kind") == "reply" and n.get("asks"))
    ]  # fmt: skip
    promises = list((await db.execute(_open_commitments(user.id, now).order_by(Commitment.due_at.asc().nullslast()).limit(20))).scalars())
    owed = list((await db.execute(_open_bills(user.id, now).order_by(AdminItem.due_at.asc()).limit(10))).scalars())
    mail = await _mail_ids(db, user.id, [r.message_id for r in [*promises, *owed] if r.message_id])
    dated = []
    for c in promises:
        ref = mail.get(c.message_id or "")
        dated.append({
            "id": f"commitment:{c.id}", "kind": "commitment", "title": clip(c.text, 200),
            "detail": f"You promised {clip(c.counterparty, 80)}" if c.counterparty else "Something you said you'd do",
            "due_at": c.due_at.isoformat() if c.due_at else None, "overdue": bool(c.due_at and c.due_at < now),
            "href": f"/inbox?mail={ref}" if ref else "", "action": "Open the email", "done": f"commitment/{c.id}",
        })  # fmt: skip
    for b in owed:
        ref = mail.get(b.message_id or "")
        amount = f" · {clip(b.amount, 30)}" if b.amount else ""
        dated.append({
            "id": f"bill:{b.id}", "kind": "bill", "title": f"{clip(b.vendor or b.kind, 100)}{amount}",
            "detail": "Renews" if b.kind == "subscription" else "Payment due",
            "due_at": b.due_at.isoformat() if b.due_at else None, "overdue": bool(b.due_at and b.due_at < now),
            "href": f"/inbox?mail={ref}" if ref else "", "action": "Open the email", "done": f"bill/{b.id}",
        })  # fmt: skip
    dated.sort(key=lambda t: t["due_at"] or "9999")
    return [*out, *dated][:MAX_TODO]


async def finish(db: AsyncSession, user_id, kind: str, item_id: int) -> bool:
    """Tick off a promise or a bill. False when it isn't this user's or isn't open."""
    if kind == "commitment":
        res = await db.execute(update(Commitment).where(Commitment.id == item_id, Commitment.user_id == user_id, Commitment.status == "open").values(status="done"))
    elif kind == "bill":
        res = await db.execute(update(AdminItem).where(AdminItem.id == item_id, AdminItem.user_id == user_id, ~AdminItem.notes.contains(PAID))
                               .values(notes=func.trim(AdminItem.notes + " " + PAID)))  # fmt: skip
    else:
        return False
    await db.execute(update(Nudge).where(Nudge.user_id == user_id, Nudge.status.in_(("pending", "sent")), Nudge.dedupe_key.like(f"{kind}:{item_id}:%"))
                     .values(status="done"))  # fmt: skip
    await db.commit()
    return bool(res.rowcount)


# ---------------------------------------------------------------- what got done, what runs next


def said(output: str | None) -> str:
    """What a run wrote, for one line. A run with no result stores an empty JSON value, which says nothing to a person."""
    text = clip(output, 180)
    return "" if text.strip() in {"null", "None", "{}", "[]", '""'} else text


async def workflow_runs(db: AsyncSession, user_id, since: datetime) -> list[dict]:
    rows = (
        await db.execute(
            select(WorkflowRun, Workflow.name).join(Workflow, Workflow.id == WorkflowRun.workflow_id)
            .where(WorkflowRun.user_id == user_id, WorkflowRun.finished_at >= since, WorkflowRun.status.in_(("succeeded", "failed")))
            .order_by(WorkflowRun.finished_at.desc()).limit(100)
        )
    ).all()  # fmt: skip
    return [
        {"id": f"run:{r.id}", "kind": "workflow", "title": name, "detail": clip(r.error, 180) if r.status == "failed" else said(r.output),
         "ok": r.status == "succeeded", "at": r.finished_at.isoformat(), "href": f"/workflows?id={r.workflow_id}&run={r.id}"}
        for r, name in rows
    ]  # fmt: skip


async def failed_jobs(db: AsyncSession, user_id, since: datetime) -> list[dict]:
    rows = (
        await db.execute(
            select(AgentJob).where(AgentJob.user_id == user_id, AgentJob.parent_id.is_(None), AgentJob.status == "failed", AgentJob.finished_at >= since)
            .order_by(AgentJob.finished_at.desc()).limit(10)
        )
    ).scalars()  # fmt: skip
    return [{"id": f"job:{j.id}", "kind": "job", "title": clip(j.title or "A task", 140), "detail": clip(j.error, 180), "ok": False,
             "at": j.finished_at.isoformat(), "href": "/runs"} for j in rows]  # fmt: skip


async def scheduled_workflows(db: AsyncSession, user_id, now: datetime) -> list[dict]:
    rows = (
        await db.execute(
            select(Workflow).where(Workflow.user_id == user_id, Workflow.enabled.is_(True), Workflow.next_run_at.is_not(None))
            .order_by(Workflow.next_run_at.asc()).limit(12)
        )
    ).scalars()
    return [{"id": f"workflow:{w.id}", "kind": "workflow", "title": w.name, "detail": "Workflow", "at": w.next_run_at.isoformat(),
             "when": "", "href": f"/workflows?id={w.id}"} for w in rows]  # fmt: skip


async def build(db: AsyncSession, user: User, board: dict, now: datetime) -> dict:
    """The digest from the board (app/today/board.py) and the user's own records."""
    since = day_start(now, user.timezone or "")
    finished = [{"id": d["id"], "kind": d["kind"], "title": d["title"], "detail": d["agent_name"], "ok": True, "at": d["at"], "href": d["href"]}
                for d in board["done_today"]]  # fmt: skip
    finished += await workflow_runs(db, user.id, since) + await failed_jobs(db, user.id, since)
    finished.sort(key=lambda d: str(d["at"] or ""), reverse=True)
    runs = [{k: c.get(k) for k in ("id", "kind", "title", "detail", "at", "when", "href")} for c in board["coming_up"]]
    runs += await scheduled_workflows(db, user.id, now)
    runs.sort(key=lambda r: str(r["at"] or "9999"))
    return {
        **{k: board[k] for k in ("greeting", "name", "date_label", "timezone", "default_agent_id")},
        "todo": await todo(db, user, now, board["needs_you"]),
        "working": board["working"],
        "done": finished[:30],
        "routines": runs[:20],
    }


# ---------------------------------------------------------------- the calendar


def events_view(events: list[dict]) -> list[dict]:
    out = []
    for e in events:
        join = str(e.get("join_url") or "")
        out.append({
            "id": str(e.get("event_id") or "") or f"{e.get('title')}|{e.get('start_iso')}", "event_id": str(e.get("event_id") or ""),
            "title": clip(e.get("title") or "Busy", 160), "start": e.get("start_iso") or "", "end": e.get("end_iso") or "",
            "people": [clip(parseaddr(str(p))[0] or str(p), 60) for p in (e.get("attendees") or []) if p][:6],
            "people_count": int(e.get("attendee_count") or len(e.get("attendees") or [])),
            "calendar": e.get("calendar") or "", "join_url": join if join.startswith("https://") else "",
        })  # fmt: skip
    return out


# ---------------------------------------------------------------- telling the user (nudges)


def _plural(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def _start(e: dict) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(e.get("start_iso") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else None


def _clock(at: datetime, tz: str) -> str:
    return at.astimezone(zone(tz)).strftime("%I:%M %p").lstrip("0")


async def _counts(db: AsyncSession, user_id, now: datetime, tz: str) -> dict[str, int]:
    async def n(stmt) -> int:
        return int((await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one())

    since = day_start(now, tz)
    return {
        "waiting": await n(select(AgentJob.id).where(AgentJob.user_id == user_id, AgentJob.parent_id.is_(None), AgentJob.status.in_(WAITING_JOBS)))
        + await n(_open_commitments(user_id, now)) + await n(_open_bills(user_id, now)),
        "mail": await n(select(InboxItem.id).where(InboxItem.user_id == user_id, InboxItem.status == "pending", InboxItem.classification.in_(("reply", "respond")),
                                                   InboxItem.alert_state != "dismissed", InboxItem.created_at > now - timedelta(days=7), NOT_OWN)),
        "done": await n(select(AgentJob.id).where(AgentJob.user_id == user_id, AgentJob.parent_id.is_(None), AgentJob.status == "done", AgentJob.finished_at >= since))
        + await n(select(WorkflowRun.id).where(WorkflowRun.user_id == user_id, WorkflowRun.status == "succeeded", WorkflowRun.finished_at >= since)),
    }  # fmt: skip


async def updates(db: AsyncSession, user: User, now: datetime, calendar: Callable | None = None) -> list[dict[str, Any]]:
    """The morning and evening digest nudges when their time has come: once each a day, and not on an empty day."""
    from app.goals import briefing

    tz = user.timezone or ""
    local = now.astimezone(zone(tz))
    prefs = briefing.settings_of(await db.get(LoopState, user.id))
    hh, mm = (int(x) for x in briefing.clean_time(prefs["time"]).split(":"))
    morning = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    evening = local.replace(hour=EVENING[0], minute=EVENING[1], second=0, microsecond=0)
    if morning <= local < morning + timedelta(hours=MORNING_HOURS):
        if prefs["on"] and prefs["channel"]:
            return []  # the morning briefing already goes to their phone: one message, not two
        part, ends = "morning", morning + timedelta(hours=MORNING_HOURS)
    elif evening <= local < evening + timedelta(hours=EVENING_HOURS):
        part, ends = "evening", evening + timedelta(hours=EVENING_HOURS)
    else:
        return []
    key = f"digest:{local.date().isoformat()}:{part}"
    if (await db.execute(select(Nudge.id).where(Nudge.user_id == user.id, Nudge.dedupe_key == key))).scalar_one_or_none():
        return []  # told already: don't read the calendar again
    counts = await _counts(db, user.id, now, tz)
    events: list[dict] = []
    if calendar is not None:
        try:
            events, _ = await calendar(db, user, 36)
        except Exception as exc:  # noqa: BLE001 - the calendar is optional
            log.info("digest: calendar read failed: %s", type(exc).__name__)
    day = local.date() if part == "morning" else local.date() + timedelta(days=1)
    todays = [(at, e) for e in events if (at := _start(e)) and at.astimezone(zone(tz)).date() == day and at > now]
    first = f"{clip(todays[0][1].get('title') or 'Your first meeting', 100)} at {_clock(todays[0][0], tz)}" if todays else ""
    waiting = [_plural(counts["mail"], "email") + " to answer"] if counts["mail"] else []
    if counts["waiting"]:
        waiting.append(_plural(counts["waiting"], "thing") + " to do")
    if part == "morning":
        parts = ([_plural(len(todays), "meeting")] if todays else []) + waiting
        if not parts:
            return []
        title, body = f"Your day: {', '.join(parts)}", f"First up: {first}." if first else "Nothing on your calendar today."
        if not events:
            body = "Open your Daily Digest to go through them."
    else:
        if not (counts["done"] or waiting or todays):
            return []
        title = f"Today: {counts['done']} finished" + (f", {' and '.join(waiting)} left" if waiting else ", nothing left waiting")
        body = f"Tomorrow starts with {first}." if first else "Your Daily Digest has the details."
    return [{"kind": "digest", "key": key, "title": title, "body": body, "href": "/digest", "action": "Open digest",
             "expires_at": ends.astimezone(timezone.utc)}]  # fmt: skip
