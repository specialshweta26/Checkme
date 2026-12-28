"""Agent tools for the user's long-term goals, and the goals block in each turn's context (docs/GOALS.md).

There is no delete tool: the agent can mark a goal done or retired, and the user sees every change on the Daily Digest. After the
turn has read third-party content, a goal the agent adds or rewrites is only proposed: the user accepts it on the Daily Digest.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from app.goals import board, service, thread

log = logging.getLogger(__name__)


class GoalsAddInput(BaseModel):
    text: str = Field(description="The goal in the user's terms, one line, e.g. 'Ship the mobile app by March'.")
    why: str = Field(default="", description="One line on what the user said or did that makes this a goal.")


class GoalSetInput(BaseModel):
    objective: str = Field(description="What this conversation should achieve, one or two lines, checkable when done.")


class GoalCompleteInput(BaseModel):
    summary: str = Field(description="One line: what was achieved.")


class TodoAddInput(BaseModel):
    title: str = Field(description="The task, short and concrete.")
    status: str = Field(default="todo", description="todo, in_progress, awaiting_approval, ready or blocked.")
    plan: str = Field(default="", description="How you'll do it, briefly.")
    acceptance: str = Field(default="", description="What done looks like.")
    assignee: str = Field(default="", description="Who does it: an agent's name, or 'you' for the user.")


class TodoUpdateInput(BaseModel):
    id: str = Field(description="The card's id, e.g. c3.")
    status: str | None = Field(default=None, description="todo, in_progress, awaiting_approval, ready, blocked, done or rejected.")
    title: str | None = None
    plan: str | None = None
    acceptance: str | None = None
    assignee: str | None = None
    notes: str | None = Field(default=None, description="Progress notes (replaces the card's notes).")
    evidence: str | None = Field(default=None, description="Proof it's done: links, ids, results.")


class GoalsUpdateInput(BaseModel):
    id: str = Field(description="The goal's id, e.g. g4k2.")
    text: str | None = Field(default=None, description="New wording, if it changed.")
    status: str | None = Field(default=None, description="active, done or retired.")


def _tainted(ctx: Any) -> bool:
    return bool(getattr(ctx, "untrusted_seen", False) or getattr(ctx, "injections", None))


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def tools(ctx: Any) -> list[StructuredTool]:
    async def goals_list() -> str:
        """List the user's long-term goals (active and proposed) with their ids."""
        ctx.used_tools.append("goals_list")
        if ctx.db is None:
            return _dumps({"goals": []})
        goals = await service.list_goals(ctx.db, ctx.user.id, ("active", "proposed"))
        return _dumps({"goals": [service.serialize(g) for g in goals], "max_active": service.MAX_ACTIVE})

    async def goals_add(text: str, why: str = "") -> str:
        """Add a long-term goal only when the user states one or clearly asks you to track it (not for one-off tasks)."""
        ctx.used_tools.append("goals_add")
        if ctx.db is None:
            return _dumps({"error": "Goals aren't available here."})
        status = "proposed" if _tainted(ctx) else "active"
        try:
            goal = await service.add_goal(ctx.db, ctx.user.id, text, source="agent", status=status, note=why)
        except service.GoalError as exc:
            return _dumps({"error": str(exc)})
        out: dict = {"goal": service.serialize(goal)}
        if goal.status == "proposed":
            out["note"] = "Saved as a proposal: the user accepts it on the Daily Digest. Tell them."
        return _dumps(out)

    async def goals_update(id: str, text: str | None = None, status: str | None = None) -> str:  # noqa: A002
        """Reword a goal or mark it done or retired. There is no delete."""
        ctx.used_tools.append("goals_update")
        if ctx.db is None:
            return _dumps({"error": "Goals aren't available here."})
        if status is not None and status not in ("active", "done", "retired"):
            return _dumps({"error": "status is active, done or retired."})
        if _tainted(ctx) and (text is not None or status == "active"):
            return _dumps({"error": "This turn read outside content, so a goal can't be rewritten now. Ask the user to change it on the Daily Digest."})
        try:
            goal = await service.update_goal(ctx.db, ctx.user.id, id, text=text, status=status)
        except service.GoalError as exc:
            return _dumps({"error": str(exc)})
        return _dumps({"goal": service.serialize(goal)})

    async def goal_set(objective: str) -> str:
        """Set this conversation's one goal when the user asks for a multi-turn objective (replaces any goal). Only the user sets a token budget."""
        ctx.used_tools.append("goal_set")
        if ctx.db is None or not getattr(ctx, "session_id", None):
            return _dumps({"error": "This conversation can't hold a goal."})
        try:
            goal = await thread.set_goal(ctx.db, ctx.user.id, ctx.session_id, objective)
        except thread.ThreadGoalError as exc:
            return _dumps({"error": str(exc)})
        return _dumps({"goal": thread.serialize(goal)})

    async def goal_get() -> str:
        """This conversation's goal: objective, status, token budget and use."""
        ctx.used_tools.append("goal_get")
        if ctx.db is None or not getattr(ctx, "session_id", None):
            return _dumps({"goal": None})
        return _dumps({"goal": thread.serialize(await thread.get(ctx.db, ctx.user.id, ctx.session_id))})

    async def goal_complete(summary: str) -> str:
        """Mark this conversation's goal complete once its objective is met, with a one-line summary."""
        ctx.used_tools.append("goal_complete")
        if ctx.db is None or not getattr(ctx, "session_id", None):
            return _dumps({"error": "This conversation has no goal."})
        try:
            goal = await thread.change(ctx.db, ctx.user.id, ctx.session_id, status="complete", summary=summary)
        except thread.ThreadGoalError as exc:
            return _dumps({"error": str(exc)})
        return _dumps({"goal": thread.serialize(goal)})

    def _board_ready() -> bool:
        return ctx.db is not None and bool(getattr(ctx, "session_id", None))

    async def todo_list() -> str:
        """The conversation's shared task board (cards the user also sees and edits beside the chat)."""
        ctx.used_tools.append("todo_list")
        if not _board_ready():
            return _dumps({"cards": []})
        return _dumps({"cards": [board.serialize(c) for c in await board.list_cards(ctx.db, ctx.user.id, ctx.session_id)]})

    async def todo_add(title: str, status: str = "todo", plan: str = "", acceptance: str = "", assignee: str = "") -> str:
        """Add a card to the conversation's shared task board, for multi-step work the user should be able to follow."""
        ctx.used_tools.append("todo_add")
        if not _board_ready():
            return _dumps({"error": "This conversation has no board."})
        if status in ("done", "rejected"):
            return _dumps({"error": "Add cards that are still to do; update them as they finish."})
        try:
            card = await board.add_card(ctx.db, ctx.user.id, ctx.session_id, title, status=status, created_by="agent",
                                        plan=plan, acceptance=acceptance, assignee=assignee)  # fmt: skip
        except board.BoardError as exc:
            return _dumps({"error": str(exc)})
        return _dumps({"card": board.serialize(card)})

    async def todo_update(id: str, status: str | None = None, title: str | None = None, plan: str | None = None,  # noqa: A002
                          acceptance: str | None = None, assignee: str | None = None, notes: str | None = None,
                          evidence: str | None = None) -> str:  # fmt: skip
        """Update a card on the board: status, notes, evidence. There is no delete; mark a dropped card rejected."""
        ctx.used_tools.append("todo_update")
        if not _board_ready():
            return _dumps({"error": "This conversation has no board."})
        try:
            card = await board.update_card(ctx.db, ctx.user.id, ctx.session_id, id, by="agent", status=status, title=title,
                                           plan=plan, acceptance=acceptance, assignee=assignee, notes=notes, evidence=evidence)  # fmt: skip
        except board.BoardError as exc:
            return _dumps({"error": str(exc)})
        return _dumps({"card": board.serialize(card)})

    return [
        StructuredTool.from_function(coroutine=goals_list, name="goals_list", description=goals_list.__doc__),
        StructuredTool.from_function(coroutine=goals_add, name="goals_add", description=goals_add.__doc__, args_schema=GoalsAddInput),
        StructuredTool.from_function(coroutine=goals_update, name="goals_update", description=goals_update.__doc__, args_schema=GoalsUpdateInput),
        StructuredTool.from_function(coroutine=goal_set, name="goal_set", description=goal_set.__doc__, args_schema=GoalSetInput),
        StructuredTool.from_function(coroutine=goal_get, name="goal_get", description=goal_get.__doc__),
        StructuredTool.from_function(coroutine=goal_complete, name="goal_complete", description=goal_complete.__doc__, args_schema=GoalCompleteInput),
        StructuredTool.from_function(coroutine=todo_list, name="todo_list", description=todo_list.__doc__),
        StructuredTool.from_function(coroutine=todo_add, name="todo_add", description=todo_add.__doc__, args_schema=TodoAddInput),
        StructuredTool.from_function(coroutine=todo_update, name="todo_update", description=todo_update.__doc__, args_schema=TodoUpdateInput),
    ]


async def turn_block(ctx: Any) -> str:
    """The goals block for this turn's context (the user's goals, then this conversation's goal); empty when there
    are none or the read fails (the turn goes on)."""
    if getattr(ctx, "db", None) is None or getattr(ctx, "user", None) is None:
        return ""
    parts = []
    try:
        parts.append(service.context_block(await service.list_goals(ctx.db, ctx.user.id, ("active",))))
        if getattr(ctx, "session_id", None):
            parts.append(thread.context_block(await thread.get(ctx.db, ctx.user.id, ctx.session_id)))
            parts.append(board.context_block(await board.list_cards(ctx.db, ctx.user.id, ctx.session_id)))
    except Exception:  # noqa: BLE001 - goals are a hint, never a reason to fail a turn
        log.info("goals: context read failed", exc_info=True)
    return "\n\n".join(p for p in parts if p)
