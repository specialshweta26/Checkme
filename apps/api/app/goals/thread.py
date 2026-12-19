"""One goal per conversation, with an optional token budget (docs/GOALS.md "Conversation goal").

- A conversation has at most one goal: an objective, a status ``active | paused | budget_limited | complete``, an
  optional budget in tokens (0 = none) and the tokens used so far.
- Each finished chat turn in the conversation adds its tokens (input + output, from the turn's usage tally,
  app/agent/usage.py). When an active goal's use reaches its budget, it becomes ``budget_limited``.
- While a goal is ``budget_limited``, a new message gets a short fixed reply (no model call) asking the user to raise
  the budget or pause the goal. Pausing, finishing or clearing the goal lifts the hold, as does a higher budget.
- The agent sees the goal and the budget left in its turn context and has ``goal_set`` / ``goal_get`` /
  ``goal_complete``. Only the user changes a budget.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import case, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ConversationGoal

log = logging.getLogger(__name__)
STATUSES = ("active", "paused", "budget_limited", "complete")
MAX_OBJECTIVE = 500
MAX_BUDGET = 50_000_000


class ThreadGoalError(ValueError):
    pass


def clean_objective(text: str) -> str:
    out = " ".join(str(text or "").split())
    if not out:
        raise ThreadGoalError("A goal needs an objective.")
    if len(out) > MAX_OBJECTIVE:
        raise ThreadGoalError(f"Keep the objective under {MAX_OBJECTIVE} characters.")
    return out


def clean_budget(value) -> int:
    try:
        n = int(value or 0)
    except (TypeError, ValueError):
        raise ThreadGoalError("The budget is a number of tokens.") from None
    if n < 0 or n > MAX_BUDGET:
        raise ThreadGoalError(f"Pick a budget from 0 (none) to {MAX_BUDGET:,} tokens.")
    return n


def _limited(goal: ConversationGoal) -> bool:
    return goal.status == "budget_limited"


def _settle(goal: ConversationGoal) -> None:
    """Status after a budget or use change: over budget limits an active goal; room again lifts the limit."""
    over = bool(goal.budget_tokens) and int(goal.used_tokens or 0) >= int(goal.budget_tokens)
    if goal.status == "active" and over:
        goal.status = "budget_limited"
    elif goal.status == "budget_limited" and not over:
        goal.status = "active"


def serialize(goal: ConversationGoal | None) -> dict | None:
    if goal is None:
        return None
    budget = int(goal.budget_tokens or 0)
    used = int(goal.used_tokens or 0)
    return {
        "session_id": str(goal.session_id),
        "objective": goal.objective,
        "status": goal.status,
        "budget_tokens": budget,
        "used_tokens": used,
        "left_tokens": max(0, budget - used) if budget else None,
        "summary": goal.summary or "",
        "updated_at": goal.updated_at.isoformat() if goal.updated_at else None,
    }


async def get(db: AsyncSession, user_id: uuid.UUID, session_id) -> ConversationGoal | None:
    if not session_id:
        return None
    return (
        await db.execute(select(ConversationGoal).where(ConversationGoal.session_id == session_id, ConversationGoal.user_id == user_id))
    ).scalar_one_or_none()


async def set_goal(db: AsyncSession, user_id: uuid.UUID, session_id, objective: str, budget_tokens: int | None = None) -> ConversationGoal:
    """Set (or replace) the conversation's goal. A new objective starts active; the budget and use carry over."""
    body = clean_objective(objective)
    goal = await get(db, user_id, session_id)
    if goal is None:
        goal = ConversationGoal(session_id=session_id, user_id=user_id, objective=body, status="active",
                                budget_tokens=clean_budget(budget_tokens), used_tokens=0)  # fmt: skip
        db.add(goal)
    else:
        goal.objective = body
        goal.summary = ""
        if goal.status == "complete":
            goal.status = "active"
        if budget_tokens is not None:
            goal.budget_tokens = clean_budget(budget_tokens)
    _settle(goal)
    goal.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(goal)
    return goal


async def change(db: AsyncSession, user_id: uuid.UUID, session_id, *, status: str | None = None,
                 budget_tokens: int | None = None, summary: str | None = None) -> ConversationGoal:  # fmt: skip
    goal = await get(db, user_id, session_id)
    if goal is None:
        raise ThreadGoalError("This conversation has no goal.")
    if budget_tokens is not None:
        goal.budget_tokens = clean_budget(budget_tokens)
    if status is not None:
        if status not in ("active", "paused", "complete"):
            raise ThreadGoalError("Status is active, paused or complete.")
        goal.status = status
    if summary is not None:
        goal.summary = str(summary or "")[:1000]
    _settle(goal)
    goal.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(goal)
    return goal


async def clear(db: AsyncSession, user_id: uuid.UUID, session_id) -> bool:
    res = await db.execute(delete(ConversationGoal).where(ConversationGoal.session_id == session_id, ConversationGoal.user_id == user_id))
    await db.commit()
    return bool(res.rowcount)


def turn_tokens(usage: dict | None) -> int:
    if not isinstance(usage, dict):
        return 0
    try:
        return max(0, int(usage.get("input") or 0) + int(usage.get("output") or 0))
    except (TypeError, ValueError):
        return 0


async def add_usage(db: AsyncSession, session_id, tokens: int) -> None:
    """Add a turn's tokens in one statement (safe with turns finishing at the same time); limit when over budget."""
    if not session_id or tokens <= 0:
        return
    new_used = ConversationGoal.used_tokens + tokens
    await db.execute(
        update(ConversationGoal)
        .where(ConversationGoal.session_id == session_id, ConversationGoal.status.in_(("active", "budget_limited")))
        .values(
            used_tokens=new_used,
            status=case(
                ((ConversationGoal.budget_tokens > 0) & (new_used >= ConversationGoal.budget_tokens), "budget_limited"),
                else_=ConversationGoal.status,
            ),
            updated_at=datetime.now(timezone.utc),
        )
    )
    await db.commit()


def held_message(goal: ConversationGoal | None) -> str:
    """The fixed reply while a goal is over budget, or "" when the turn may run."""
    if goal is None or not _limited(goal):
        return ""
    return (
        f"This conversation has used its token budget ({int(goal.used_tokens):,} of {int(goal.budget_tokens):,} tokens) "
        f"for the goal “{goal.objective}”, so I've stopped here. Raise the budget, or pause or finish the goal, "
        "in the goal bar above to keep going."
    )


async def held_for(db: AsyncSession, user_id: uuid.UUID, session_id) -> str:
    """The hold reply for this conversation, or "" (also when the goal can't be read: a turn is never blocked by it)."""
    try:
        goal = await get(db, user_id, session_id)
        return held_message(goal) if isinstance(goal, ConversationGoal) else ""
    except Exception:  # noqa: BLE001
        log.warning("conversation goal: hold check failed", exc_info=True)
        return ""


def context_block(goal: ConversationGoal | None) -> str:
    if goal is None or goal.status == "complete":
        return ""
    lines = [f"## This conversation's goal ({goal.status})", goal.objective[:MAX_OBJECTIVE]]
    if goal.budget_tokens:
        left = max(0, int(goal.budget_tokens) - int(goal.used_tokens or 0))
        lines.append(f"Token budget: {int(goal.used_tokens or 0):,} of {int(goal.budget_tokens):,} used, {left:,} left. "
                     "Work efficiently; when little is left, wrap up and say what remains.")  # fmt: skip
    if goal.status == "paused":
        lines.append("The user paused this goal: answer what they ask; don't push the goal forward unasked.")
    else:
        lines.append("When the objective is met, call goal_complete with a one-line summary.")
    return "\n".join(lines)
