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

from app.goals import board, coach, service, thread

log = logging.getLogger(__name__)


class GoalsAddInput(BaseModel):
    text: str = Field(description="The goal in the user's terms, one line, e.g. 'Ship the mobile app by March'.")
    why: str = Field(default="", description="One line on what the user said or did that makes this a goal.")


    about: str = Field(default="", description="Two or three sentences: where they start from, what success looks like and by when, what to respect.")
    category: str = Field(default="", description="One word for the part of life it belongs to.")
    icon: str = Field(default="", description="One emoji that fits this goal.")
    uses_health: bool = Field(default=False, description="True when their phone's health data (health_read) shows how this goal is going and "
                             "they agree you may look at it. Your check-ins then read it.")  # fmt: skip
    steps: list[str] = Field(default_factory=list, description="The plan you agreed on: short, concrete steps in order.")
    headline: str = Field(default="", description="Where it stands now and what comes next, one line under 90 characters.")
    rhythm: str = Field(default="", description="The check-ins they agreed to, in words, e.g. 'Mondays 9:30 after the weigh-in'.")
    next_check_in: str = Field(default="", description="ISO time of your first check-in. You will write to them first then.")
    any_hour: bool = Field(default=False, description="True only if they asked for check-ins at a time inside their quiet hours.")


class GoalLogInput(BaseModel):
    id: str = Field(description="The goal's id, e.g. g4k2.")
    title: str = Field(description="What happened, a few words, with the number if there is one: 'Weighed in at 89.4 kg'.")
    detail: str = Field(default="", description="One line of context, e.g. the change since the start.")
    headline: str | None = Field(default=None, description="The goal's new one-line status.")
    steps_done: list[int] = Field(default_factory=list, description="Numbers of the plan's steps this finishes (1 is the first).")
    event: dict | None = Field(default=None, description="A calendar event you just created for the goal: title, when (its start as an ISO time with offset), link.")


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
    status: str | None = Field(default=None, description="active, done or retired (paused). Its routines and reminders stop with it.")
    about: str | None = Field(default=None, description="Their situation, target and limits, rewritten in full.")
    category: str | None = Field(default=None, description="One word for the part of life it belongs to.")
    icon: str | None = Field(default=None, description="One emoji that fits this goal.")
    uses_health: bool | None = Field(default=None, description="True when their phone's health data (health_read) shows how this goal is going and "
                             "they agree you may look at it. Your check-ins then read it.")  # fmt: skip
    steps: list[str] | None = Field(default=None, description="The whole plan as it should be now, in order. Steps kept in the same words keep their tick.")
    headline: str | None = Field(default=None, description="Where it stands now and what comes next, one line.")
    rhythm: str | None = Field(default=None, description="The check-ins agreed, in words.")
    next_check_in: str | None = Field(default=None, description="ISO time of the next check-in: you write to them then by yourself. The only way to set or move a check-in.")
    any_hour: bool | None = Field(default=None, description="True only if they asked for check-ins inside their quiet hours.")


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

    async def _plan(short_id: str, **fields: Any) -> str:
        """Save plan fields and tie the goal to this chat. Returns what was wrong with the check-in time, if anything."""
        here = {"session_id": getattr(ctx, "session_id", None), "agent_id": getattr(getattr(ctx, "agent", None), "id", None)}
        problem = ""
        try:
            await coach.save_plan(ctx.db, ctx.user, short_id, **fields, **here)
        except service.GoalError as exc:  # a bad time shouldn't lose the plan
            problem = str(exc)
            await coach.save_plan(ctx.db, ctx.user, short_id, **{**fields, "next_check_in": None}, **here)
        return problem

    async def goals_log(id: str, title: str, detail: str = "", headline: str | None = None, steps_done: list[int] | None = None,  # noqa: A002
                        event: dict | None = None) -> str:  # fmt: skip
        """Write progress on a goal into its log: what the user reports (a number, a session done or missed, a decision), a finished
        step, or a calendar event you made for it. Do it whenever they tell you, without being asked to track it."""
        ctx.used_tools.append("goals_log")
        if ctx.db is None:
            return _dumps({"error": "Goals aren't available here."})
        try:
            goal = await coach.record(ctx.db, ctx.user, id, title, detail, headline=headline, steps_done=steps_done, event=event)
        except service.GoalError as exc:
            return _dumps({"error": str(exc)})
        return _dumps({"goal": service.serialize(goal)})

    async def goals_add(text: str, why: str = "", about: str = "", category: str = "", steps: list[str] | None = None,
                        headline: str = "", rhythm: str = "", next_check_in: str = "", any_hour: bool = False, icon: str = "",
                        uses_health: bool = False) -> str:  # fmt: skip
        """Save a long-term goal the user states or asks you to follow (not a one-off task), with the plan you worked out together.
        First ask what you need, one short question at a time, three at most (skip what you already know). Then propose a plan of a
        few steps, when you will check in, and what you can set up for it: reminders of something to do (set_reminder), work that
        repeats (schedule_task), calendar events. Only when they agree, save it here with all fields and set those up, passing the
        goal's id as goal_id. Check-ins need nothing set up: at next_check_in you write to them first, by yourself."""
        ctx.used_tools.append("goals_add")
        if ctx.db is None:
            return _dumps({"error": "Goals aren't available here."})
        status = "proposed" if _tainted(ctx) else "active"
        try:
            goal = await service.add_goal(ctx.db, ctx.user.id, text, source="agent", status=status, note=why)
        except service.GoalError as exc:
            return _dumps({"error": str(exc)})
        out: dict = {}
        if goal.status == "active" or goal.status == "proposed":
            out["check_in_problem"] = await _plan(goal.short_id, about=about or None, category=category or None, steps=steps or None,
                                                  headline=headline or None, rhythm=rhythm or None, next_check_in=next_check_in or None,
                                                  any_hour=any_hour or None, icon=icon or None, uses_health=uses_health or None)  # fmt: skip
            if not out["check_in_problem"]:
                del out["check_in_problem"]
            goal = await service.get_goal(ctx.db, ctx.user.id, goal.short_id) or goal
        out["goal"] = service.serialize(goal)
        if goal.status == "proposed":
            out["note"] = "Saved as a proposal: the user accepts it on the Daily Digest. Tell them."
        return _dumps(out)

    async def goals_update(id: str, text: str | None = None, status: str | None = None, about: str | None = None,  # noqa: A002
                           category: str | None = None, steps: list[str] | None = None, headline: str | None = None,
                           rhythm: str | None = None, next_check_in: str | None = None, any_hour: bool | None = None,
                           icon: str | None = None, uses_health: bool | None = None) -> str:  # fmt: skip
        """Change a goal: its wording, plan, check-ins, or status (done, retired). Send only what changes. There is no delete.
        Use it to save the plan of a goal that has none, and whenever the plan or the check-ins should adapt."""
        ctx.used_tools.append("goals_update")
        if ctx.db is None:
            return _dumps({"error": "Goals aren't available here."})
        if status is not None and status not in ("active", "done", "retired"):
            return _dumps({"error": "status is active, done or retired."})
        if _tainted(ctx) and (text is not None or about is not None or steps is not None or status == "active"):
            return _dumps({"error": "This turn read outside content, so a goal can't be rewritten in it. Show the user the change and "
                                    "save it in your next turn, when they agree."})  # fmt: skip
        fields = {"about": about, "category": category, "steps": steps, "headline": headline, "rhythm": rhythm,
                  "next_check_in": next_check_in, "any_hour": any_hour, "icon": icon, "uses_health": uses_health}  # fmt: skip
        out: dict = {}
        try:
            goal = await service.update_goal(ctx.db, ctx.user.id, id, text=text, status=status)
            if any(v is not None for v in fields.values()):
                problem = await _plan(goal.short_id, **fields)
                if problem:
                    out["check_in_problem"] = problem
                goal = await service.get_goal(ctx.db, ctx.user.id, goal.short_id) or goal
        except service.GoalError as exc:
            return _dumps({"error": str(exc)})
        return _dumps({"goal": service.serialize(goal), **out})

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
        StructuredTool.from_function(coroutine=goals_log, name="goals_log", description=goals_log.__doc__, args_schema=GoalLogInput),
        StructuredTool.from_function(coroutine=goal_set, name="goal_set", description=goal_set.__doc__, args_schema=GoalSetInput),
        StructuredTool.from_function(coroutine=goal_get, name="goal_get", description=goal_get.__doc__),
        StructuredTool.from_function(coroutine=goal_complete, name="goal_complete", description=goal_complete.__doc__, args_schema=GoalCompleteInput),
        StructuredTool.from_function(coroutine=todo_list, name="todo_list", description=todo_list.__doc__),
        StructuredTool.from_function(coroutine=todo_add, name="todo_add", description=todo_add.__doc__, args_schema=TodoAddInput),
        StructuredTool.from_function(coroutine=todo_update, name="todo_update", description=todo_update.__doc__, args_schema=TodoUpdateInput),
    ]


async def followed_here(ctx: Any) -> bool:
    """Whether this chat follows one of the user's goals, or they may be answering a check-in: then its tools must be here."""
    if getattr(ctx, "db", None) is None or getattr(ctx, "user", None) is None:
        return False
    try:
        active = await service.list_goals(ctx.db, ctx.user.id, ("active",))
        return bool(await coach.turn_note(ctx.db, ctx.user, getattr(ctx, "session_id", None), active))
    except Exception:  # noqa: BLE001
        log.info("goals: link check failed", exc_info=True)
        return False


async def turn_block(ctx: Any) -> str:
    """The goals block for this turn's context (the user's goals, then this conversation's goal); empty when there
    are none or the read fails (the turn goes on)."""
    if getattr(ctx, "db", None) is None or getattr(ctx, "user", None) is None:
        return ""
    parts = []
    try:
        active = await service.list_goals(ctx.db, ctx.user.id, ("active",))
        parts.append(service.context_block(active))
        parts.append(await coach.turn_note(ctx.db, ctx.user, getattr(ctx, "session_id", None), active))
        if getattr(ctx, "session_id", None):
            parts.append(thread.context_block(await thread.get(ctx.db, ctx.user.id, ctx.session_id)))
            parts.append(board.context_block(await board.list_cards(ctx.db, ctx.user.id, ctx.session_id)))
    except Exception:  # noqa: BLE001 - goals are a hint, never a reason to fail a turn
        log.info("goals: context read failed", exc_info=True)
    return "\n\n".join(p for p in parts if p)
