"""Needs you (docs/NEEDS_YOU.md): everything that waits for the user, from every part of Lumio, in one list with the most
urgent first. Approvals and questions from agents, workflow runs that wait to start, mail to answer, promises and bills
coming due, goal check-ins and suggested goals.

It only reads: each item carries what the page needs to call the action that already exists for it (approve a job, send
the reply, tick off a bill). Nothing here is written by a model, and every query is limited to the signed-in user.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ChatMessage, Goal, InboxItem, LoopNote, Nudge, User, Workflow, WorkflowRun
from app.nudges.service import clip

GROUPS = ("approvals", "replies", "bills", "goals")
SOON = timedelta(hours=24)
CHECKIN_FOR = timedelta(days=7)  # an unanswered check-in stops asking after this long
RUNS_FOR = timedelta(days=7)
LATER = "needs:"  # the reminder that puts an item off (app/nudges) has this key + the item's id


def _iso(at: datetime | None) -> str | None:
    return at.isoformat() if at else None


def _time(value) -> datetime | None:
    try:
        at = value if isinstance(value, datetime) else datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def sender_name(sender: str) -> str:
    name, address = parseaddr(sender or "")
    return clip(name or address or "Someone", 80)


def _item(id: str, group: str, kind: str, title: str, who: str, **extra) -> dict:
    return {"id": id, "group": group, "kind": kind, "title": clip(title, 200), "who": who, "why": "", "quote": None, "lines": [], "text": "",
            "due_at": None, "expires_at": None, "since": None, "href": "", "tier": 5, **extra}  # fmt: skip


# ---------------------------------------------------------------- each source


async def _approvals(db: AsyncSession, user: User) -> list[dict]:
    from app.approvals import service as approvals

    out = []
    for i in (await approvals.queue(db, user))["items"]:
        kind, name = i["kind"], i["agent_name"] or "Your agent"
        why = {"plan": f"{name} wrote a plan and needs your go-ahead.", "action": f"{name} stopped here and needs your yes.",
               "chat": f"{name} stopped here and needs your yes.", "question": f"{name} can't go on without your answer.",
               "handoff": f"{name} needs you on the computer for a moment."}[kind]  # fmt: skip
        if i.get("expired"):
            why = f"This approval ran out. Ask {name} in the chat to prepare it again."
        out.append(_item(
            i["id"], "approvals", kind, i["title"], name, why=why, lines=i["lines"], text=i.get("text") or "", since=i.get("since"),
            expires_at=i.get("expires_at"), tier=9 if i.get("expired") else 0 if kind in ("chat", "handoff") else 3 if kind == "plan" else 1,
            href=f"/chat?c={i['session_id']}" if i.get("session_id") else "",
            **{k: i.get(k) for k in ("agent_id", "agent_name", "agent_color", "agent_avatar", "session_id", "job_id", "job_title", "token",
                                     "message_id", "options", "expired") if i.get(k) is not None},
        ))  # fmt: skip
    return out


async def _runs(db: AsyncSession, user_id, now: datetime) -> list[dict]:
    """Workflow runs that wait for a yes before they start, or before they send an API request."""
    rows = (await db.execute(
        select(WorkflowRun, Workflow.name).join(Workflow, Workflow.id == WorkflowRun.workflow_id)
        .where(WorkflowRun.user_id == user_id, WorkflowRun.status.in_(("awaiting_approval", "waiting_approval")), WorkflowRun.created_at > now - RUNS_FOR)
        .order_by(WorkflowRun.created_at.asc()).limit(20)
    )).all()  # fmt: skip
    out = []
    for run, name in rows:
        base = {"run_id": str(run.id), "since": _iso(run.created_at), "href": f"/workflows?id={run.workflow_id}&run={run.id}", "tier": 1}
        if run.status == "awaiting_approval":
            started = {"schedule": "Its schedule started it.", "webhook": "Another app started it."}.get(run.trigger, "Something you set up started it.")
            out.append(_item(f"run:{run.id}", "approvals", "run", f"Run {name}", "Workflow", why=f"{started} It waits for your yes before it runs.",
                             text=clip(run.input, 1200), **base))  # fmt: skip
            continue
        for step in run.steps or []:
            review = (step.get("data") or {}).get("review") if isinstance(step.get("data"), dict) else None
            if step.get("status") == "needs_approval" and isinstance(review, dict) and review.get("token"):
                out.append(_item(f"run:{run.id}:{step.get('id')}", "approvals", "request", f"Send the request in {name}", "Workflow",
                                 why="Read the exact request before it is sent.", review_id=review["token"],
                                 lines=[f"Method: {review.get('method')}", f"Address: {clip(review.get('url'), 200)}"], **base))  # fmt: skip
                break
    return out  # a step that waits for an agent's action is in the approvals queue already


async def _replies(db: AsyncSession, user: User) -> list[dict]:
    from app.inbox.alerts import LABELS, open_alerts, other_replies
    from app.inbox.service import received_sort_key

    first = await open_alerts(db, user.id)
    rows = first + await other_replies(db, user.id, {i.id for i in first})
    out = []
    for m in rows:
        name = sender_name(m.sender)
        why = {"promise": f"{name} wrote about something you promised.", "urgent": f"{name} says it is urgent.",
               "key_contact": f"{name} is one of your key people."}.get(m.alert_reason, f"{name} is waiting for a reply.")  # fmt: skip
        out.append(_item(
            f"mail:{m.id}", "replies", "mail", m.subject or "(no subject)", name, why=why, label=LABELS.get(m.alert_reason, ""),
            quote={"from": name, "at": m.received_at, "text": m.summary or m.snippet}, mail_id=str(m.id), draft=m.draft or "",
            since=received_sort_key(m.received_at, m.created_at).isoformat(), href=f"/inbox?mail={m.id}",
            tier={"promise": 2, "urgent": 1, "key_contact": 3}.get(m.alert_reason, 5),
        ))  # fmt: skip
    return out


async def _dated(db: AsyncSession, user_id, now: datetime) -> list[dict]:
    """Promises and bills coming due, the same ones as on the Daily Digest."""
    from app.digest.service import _open_bills, _open_commitments
    from app.models import AdminItem, Commitment

    promises = list((await db.execute(_open_commitments(user_id, now).order_by(Commitment.due_at.asc().nullslast()).limit(20))).scalars())
    owed = list((await db.execute(_open_bills(user_id, now).order_by(AdminItem.due_at.asc()).limit(20))).scalars())
    ids = [r.message_id for r in [*promises, *owed] if r.message_id]
    mail = {}
    if ids:
        mail = {m.message_id: m for m in (await db.execute(select(InboxItem).where(InboxItem.user_id == user_id, InboxItem.message_id.in_(ids)))).scalars()}

    def rest(row) -> dict:
        m = mail.get(row.message_id or "")
        return {"due_at": _iso(row.due_at), "since": _iso(row.created_at), "href": f"/inbox?mail={m.id}" if m else "",
                "quote": {"from": m.subject or sender_name(m.sender), "at": m.received_at, "text": m.summary or m.snippet} if m else None,
                "tier": 4 if not row.due_at or row.due_at > now + SOON else 2, "record_id": row.id}  # fmt: skip

    out = [
        _item(f"commitment:{c.id}", "replies", "promise", c.text, f"You promised {clip(c.counterparty, 80)}" if c.counterparty else "Your promise",
              why=f"You told {clip(c.counterparty, 80)} you would do this." if c.counterparty else "You said you would do this.", **rest(c))
        for c in promises
    ]  # fmt: skip
    for b in owed:
        name = clip(b.vendor or b.kind, 100)
        renews = b.kind == "subscription"
        out.append(_item(f"bill:{b.id}", "bills", "bill", f"{name} renews" if renews else f"Pay {name}", clip(b.amount, 40) or name,
                         why="A subscription is about to renew." if renews else "A payment is due.",
                         lines=[f"Amount: {clip(b.amount, 40)}"] if b.amount else [], **rest(b)))  # fmt: skip
    return out


async def _goals(db: AsyncSession, user_id, now: datetime) -> list[dict]:
    goals = list((await db.execute(select(Goal).where(Goal.user_id == user_id, Goal.status.in_(("active", "proposed"))))).scalars())
    asked = {}
    for g in goals:
        coach = g.coach or {}
        at = _time(coach.get("last_at"))
        if g.status == "active" and coach.get("last_message") and coach.get("session_id") and at and at > now - CHECKIN_FOR:
            asked[uuid.UUID(str(coach["session_id"]))] = at
    replied = {}
    if asked:
        rows = await db.execute(select(ChatMessage.session_id, func.max(ChatMessage.created_at))
                                .where(ChatMessage.session_id.in_(asked), ChatMessage.user_id == user_id, ChatMessage.role == "user").group_by(ChatMessage.session_id))  # fmt: skip
        replied = dict(rows.all())
    out = []
    for g in goals:
        coach = g.coach or {}
        if g.status == "proposed":
            out.append(_item(f"goal:{g.short_id}", "goals", "goal", g.text, "Suggested goal", why=g.note or "Lumio thinks this is something you are working toward.",
                             goal_id=g.short_id, since=_iso(g.created_at), href="/goals"))  # fmt: skip
            continue
        sess = uuid.UUID(str(coach["session_id"])) if coach.get("session_id") else None
        if sess in asked and _time(coach.get("last_at")) == asked[sess] and not (replied.get(sess) and replied[sess] > asked[sess]):
            out.append(_item(f"checkin:{g.short_id}:{int(asked[sess].timestamp())}", "goals", "checkin", g.text, "Goal check-in",
                             why="A check-in on one of your goals.", text=clip(coach["last_message"], 1200), goal_id=g.short_id, session_id=str(sess),
                             agent_id=coach.get("agent_id"), since=_iso(asked[sess]), href=f"/chat?c={sess}"))  # fmt: skip
    texts = {g.short_id: g.text for g in goals}
    notes = (await db.execute(select(LoopNote).where(LoopNote.user_id == user_id, LoopNote.kind == "reflect", LoopNote.status == "new")
                              .order_by(LoopNote.created_at.desc()).limit(10))).scalars()  # fmt: skip
    for n in notes:
        data = n.data or {}
        about = texts.get(data.get("goal") or "")
        if not about:
            continue
        title = {"done": f"Finish “{clip(about, 120)}”?", "retire": f"Stop working on “{clip(about, 120)}”?"}.get(data.get("op"), f"Reword “{clip(about, 120)}”?")
        out.append(_item(f"proposal:{n.id}", "goals", "proposal", title, "Goals", why=n.text or "A suggested change to your goals.", text=data.get("text") or "",
                         record_id=n.id, since=_iso(n.created_at), href="/goals"))  # fmt: skip
    return out


# ---------------------------------------------------------------- the list


def order(item: dict) -> tuple:
    """Most urgent first: what runs out in minutes, then agents that are stuck, then what is due by tomorrow, then the rest.
    Within a step, the nearest deadline comes first, then what has waited longest. What has run out comes last, newest first."""
    expires = item.get("expires_at")
    if item.get("expired"):
        return (item["tier"], -(expires or 0), "", "")
    return (item["tier"], expires or float("inf"), item.get("due_at") or "9999", item.get("since") or "9999")


async def _put_off(db: AsyncSession, user_id, now: datetime) -> set[str]:
    rows = await db.execute(select(Nudge.dedupe_key).where(Nudge.user_id == user_id, Nudge.status == "pending", Nudge.notify_at > now,
                                                           Nudge.dedupe_key.like(f"{LATER}%")))  # fmt: skip
    return {k[len(LATER):] for (k,) in rows}


async def items(db: AsyncSession, user: User, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    found = [*await _approvals(db, user), *await _runs(db, user.id, now), *await _replies(db, user), *await _dated(db, user.id, now), *await _goals(db, user.id, now)]
    later = await _put_off(db, user.id, now)
    shown = sorted((i for i in found if i["id"] not in later), key=order)
    return [{k: v for k, v in i.items() if k != "tier"} for i in shown]


async def listing(db: AsyncSession, user: User, now: datetime | None = None) -> dict:
    rows = await items(db, user, now)
    return {"items": rows, "count": waiting(rows), "counts": {g: waiting([i for i in rows if i["group"] == g]) for g in GROUPS}}


def waiting(rows: list[dict]) -> int:
    """How many still need the user. What has run out stays on the list, but nothing can be decided about it any more."""
    return sum(1 for i in rows if not i.get("expired"))


async def later(db: AsyncSession, user: User, item_id: str, now: datetime | None = None) -> datetime:
    """Put an item off until tomorrow morning: it leaves the list, and a reminder brings it back."""
    from app.nudges import service as nudges

    now = now or datetime.now(timezone.utc)
    item = next((i for i in await items(db, user, now) if i["id"] == item_id), None)
    if item is None:
        raise LookupError("That's already done, or it isn't on your list.")
    if item.get("expires_at"):
        raise ValueError("This one runs out in a few minutes, so it can't wait until tomorrow.")
    at = nudges.next_morning(nudges.settings_of(await nudges.get_state(db, user.id)), user.timezone or "", now)
    key = clip(LATER + item_id, 300)
    made = await nudges.add(db, user.id, kind="reminder", key=key, title=item["title"], body=item["who"], href=f"/needs?item={item_id}",
                            action="Open", notify_at=at, source={"needs": item_id})  # fmt: skip
    if made is None:  # put off before: use the same reminder again
        await db.execute(update(Nudge).where(Nudge.user_id == user.id, Nudge.dedupe_key == key)
                         .values(status="pending", notify_at=at, push_state="", push_at=None, seen=False, snoozes=Nudge.snoozes + 1))  # fmt: skip
    await db.commit()
    return at
