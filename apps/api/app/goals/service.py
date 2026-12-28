"""Long-term goals (docs/GOALS.md): what the user is working toward, shared by all of their agents.

- At most ``MAX_ACTIVE`` active goals per user, each with a short stable id (``g4k2``) the agent and the app use.
- The user adds, edits, finishes and retires goals on the Daily Digest. Agents read them every turn (a small block in the turn's
  context, ``context_block``) and can add or edit them with tools.
- A goal an agent writes after reading third-party content (a web page, an email) can't go live on its own: it is
  saved as ``proposed`` and waits on the Daily Digest for the user's one-click accept. Proposed goals never reach the prompt.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Goal

MAX_ACTIVE = 12
MAX_TEXT = 300
MAX_NOTE = 400
STATUSES = ("active", "proposed", "done", "retired")
SOURCES = ("user", "agent", "reflect")
CONTEXT_CHARS = 2000  # about 500 tokens
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


class GoalError(ValueError):
    """A goal change the user or agent asked for that can't be made (shown to them as is)."""


def clean_text(text: str) -> str:
    out = " ".join(str(text or "").split())
    if not out:
        raise GoalError("A goal needs some words.")
    if len(out) > MAX_TEXT:
        raise GoalError(f"Keep a goal under {MAX_TEXT} characters.")
    return out


def new_short_id() -> str:
    return "g" + "".join(secrets.choice(_ALPHABET) for _ in range(4))


def serialize(goal: Goal) -> dict:
    return {
        "id": goal.short_id,
        "plan": getattr(goal, "plan", None) or {},
        **coach_view(goal),
        "text": goal.text,
        "status": goal.status,
        "source": goal.source,
        "note": goal.note or "",
        "created_at": goal.created_at.isoformat() if goal.created_at else None,
        "updated_at": goal.updated_at.isoformat() if goal.updated_at else None,
    }


def coach_view(goal: Goal) -> dict:
    """What the app shows about how the assistant follows this goal (app/goals/coach.py)."""
    coach = getattr(goal, "coach", None) or {}
    at = getattr(goal, "checkin_at", None)
    return {
        "about": coach.get("about") or "",
        "headline": coach.get("headline") or "",
        "rhythm": coach.get("rhythm") or "",
        "next_check_in": at.isoformat() if at and goal.status == "active" else None,
        "check_ins": "off" if coach.get("off") else "resting" if coach.get("resting") else "on",
        "icon": coach.get("icon") or "",
        "uses_health": bool(coach.get("uses_health")),
        "session_id": coach.get("session_id"),
        "agent_id": coach.get("agent_id"),
    }


async def list_goals(db: AsyncSession, user_id: uuid.UUID, statuses: tuple[str, ...] | None = None) -> list[Goal]:
    q = select(Goal).where(Goal.user_id == user_id)
    if statuses:
        q = q.where(Goal.status.in_(statuses))
    rows = (await db.execute(q.order_by(Goal.created_at.asc(), Goal.id.asc()))).scalars().all()
    return list(rows)


async def get_goal(db: AsyncSession, user_id: uuid.UUID, short_id: str) -> Goal | None:
    key = str(short_id or "").strip().lower()
    if not key:
        return None
    return (await db.execute(select(Goal).where(Goal.user_id == user_id, Goal.short_id == key))).scalar_one_or_none()


async def _active_count(db: AsyncSession, user_id: uuid.UUID) -> int:
    return int(
        (
            await db.execute(
                select(func.count()).select_from(Goal).where(Goal.user_id == user_id, Goal.status == "active")
            )
        ).scalar_one()
    )


async def _check_room(db: AsyncSession, user_id: uuid.UUID) -> None:
    if await _active_count(db, user_id) >= MAX_ACTIVE:
        raise GoalError(f"You already have {MAX_ACTIVE} active goals. Finish or retire one first.")


async def add_goal(db: AsyncSession, user_id: uuid.UUID, text: str, *, source: str = "user", status: str = "active",
                   note: str = "", plan: dict | None = None, follow: bool = False) -> Goal:  # fmt: skip
    """``follow``: the user just typed it, so the assistant writes to them at once to plan it (app/goals/coach.py)."""
    body = clean_text(text)
    if status not in ("active", "proposed"):
        raise GoalError("A new goal is active or proposed.")
    if source not in SOURCES:
        source = "agent"
    same = [g for g in await list_goals(db, user_id, ("active", "proposed")) if g.text.lower() == body.lower()]
    if same:
        return same[0]
    if status == "active":
        await _check_room(db, user_id)
    taken = set((await db.execute(select(Goal.short_id).where(Goal.user_id == user_id))).scalars().all())
    short = new_short_id()
    while short in taken:
        short = new_short_id()
    goal = Goal(
        plan=plan or {},
        user_id=user_id,
        short_id=short,
        text=body,
        status=status,
        source=source,
        note=str(note or "")[:MAX_NOTE],
    )
    if status == "active" and follow:
        from app.goals.coach import FIRST_AFTER

        goal.checkin_at = datetime.now(timezone.utc) + FIRST_AFTER
    db.add(goal)
    await db.commit()
    await db.refresh(goal)
    return goal


async def update_goal(db: AsyncSession, user_id: uuid.UUID, short_id: str, *, text: str | None = None,
                      status: str | None = None, note: str | None = None, plan: dict | None = None) -> Goal:  # fmt: skip
    goal = await get_goal(db, user_id, short_id)
    if goal is None:
        raise GoalError(f"No goal {short_id!r}.")
    if text is not None:
        goal.text = clean_text(text)
    if status is not None:
        if status not in STATUSES:
            raise GoalError(f"Status is one of {', '.join(STATUSES)}.")
        if status == "active" and goal.status != "active":
            await _check_room(db, user_id)
        from app.goals import coach

        was, goal.status = goal.status, status
        await coach.status_changed(db, goal, was)
    if plan is not None:
        goal.plan = plan
    if note is not None:
        goal.note = str(note or "")[:MAX_NOTE]
    goal.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(goal)
    return goal


def context_block(goals: list[Goal], limit: int = CONTEXT_CHARS) -> str:
    """The user's active goals for the turn's context, about 500 tokens at most."""
    active = [g for g in goals if g.status == "active"]
    if not active:
        return ""
    head = "## The user's long-term goals (ids for goals_update; weigh work against them, don't recite them)"
    lines = [head]
    used = len(head)
    for goal in active[:MAX_ACTIVE]:
        line = f"- [{goal.short_id}] {goal.text[:200]}"
        steps = (getattr(goal, "plan", None) or {}).get("steps", [])
        pending = next((s["text"] for s in steps if not s["done"]), None)
        if steps:
            line += f" ({sum(s['done'] for s in steps)}/{len(steps)} steps)"
            if pending:
                line += f" Next: {pending[:120]}"
        if used + len(line) + 1 > limit:
            lines.append("- …more goals: goals_list")
            break
        headline = str((getattr(goal, "coach", None) or {}).get("headline") or "")
        if headline and used + len(line) + len(headline) + 12 <= limit:
            line += f" Now: {headline[:160]}"
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)
