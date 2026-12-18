"""Agent tools for the user's long-term goals, and the goals block in each turn's context (docs/GOALS.md).

There is no delete tool: the agent can mark a goal done or retired, and the user sees every change on Today. After the
turn has read third-party content, a goal the agent adds or rewrites is only proposed: the user accepts it on Today.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from app.goals import service

log = logging.getLogger(__name__)


class GoalsAddInput(BaseModel):
    text: str = Field(description="The goal in the user's terms, one line, e.g. 'Ship the mobile app by March'.")
    why: str = Field(default="", description="One line on what the user said or did that makes this a goal.")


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
            out["note"] = "Saved as a proposal: the user accepts it on Today. Tell them."
        return _dumps(out)

    async def goals_update(id: str, text: str | None = None, status: str | None = None) -> str:  # noqa: A002
        """Reword a goal or mark it done or retired. There is no delete."""
        ctx.used_tools.append("goals_update")
        if ctx.db is None:
            return _dumps({"error": "Goals aren't available here."})
        if status is not None and status not in ("active", "done", "retired"):
            return _dumps({"error": "status is active, done or retired."})
        if _tainted(ctx) and (text is not None or status == "active"):
            return _dumps({"error": "This turn read outside content, so a goal can't be rewritten now. Ask the user to change it on Today."})
        try:
            goal = await service.update_goal(ctx.db, ctx.user.id, id, text=text, status=status)
        except service.GoalError as exc:
            return _dumps({"error": str(exc)})
        return _dumps({"goal": service.serialize(goal)})

    return [
        StructuredTool.from_function(coroutine=goals_list, name="goals_list", description=goals_list.__doc__),
        StructuredTool.from_function(coroutine=goals_add, name="goals_add", description=goals_add.__doc__, args_schema=GoalsAddInput),
        StructuredTool.from_function(coroutine=goals_update, name="goals_update", description=goals_update.__doc__, args_schema=GoalsUpdateInput),
    ]


async def turn_block(ctx: Any) -> str:
    """The goals block for this turn's context; empty when there are none or the read fails (the turn goes on)."""
    if getattr(ctx, "db", None) is None or getattr(ctx, "user", None) is None:
        return ""
    try:
        return service.context_block(await service.list_goals(ctx.db, ctx.user.id, ("active",)))
    except Exception:  # noqa: BLE001 - goals are a hint, never a reason to fail a turn
        log.info("goals: context read failed", exc_info=True)
        return ""
