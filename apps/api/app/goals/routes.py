"""/api/goals: the user's long-term goals (docs/GOALS.md)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from typing import Literal
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.goals import board, briefing, coach, loop, reflect, service, thread
from app.models import User

router = APIRouter(prefix="/goals", tags=["goals"])


class Milestone(BaseModel):
    text: str = Field(min_length=1, max_length=180)
    done: bool = False

    @field_validator("text")
    @classmethod
    def clean(cls, value):
        text = " ".join(value.split())
        if not text:
            raise ValueError("Enter a subgoal")
        return text


class GoalPlan(BaseModel):
    category: str = Field("Other", max_length=40)
    steps: list[Milestone] = Field(default_factory=list, max_length=30)


class Preferences(BaseModel):
    style: Literal["conversational", "brief", "detailed"] | None = None
    hidden: list[str] | None = Field(None, max_length=100)
    favorites: list[str] | None = Field(None, max_length=100)

    @field_validator("hidden", "favorites")
    @classmethod
    def ids(cls, values):
        if values is not None and any(not v or len(v) > 80 for v in values):
            raise ValueError("Invalid idea ID")
        return values


@router.get("/preferences/chat")
async def read_preferences(user: User = Depends(current_user)):
    return {"style": "conversational", "hidden": [], "favorites": [], **(user.assistant_prefs or {})}


@router.patch("/preferences/chat")
async def write_preferences(body: Preferences, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    user.assistant_prefs = {**(user.assistant_prefs or {}), **body.model_dump(exclude_none=True)}
    await db.commit()
    return await read_preferences(user)


class GoalIn(BaseModel):
    plan: GoalPlan | None = None
    text: str


class GoalPatch(BaseModel):
    plan: GoalPlan | None = None
    text: str | None = None
    status: str | None = None


@router.get("")
async def list_goals(all: bool = False, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    statuses = None if all else ("active", "proposed")
    goals = await service.list_goals(db, user.id, statuses)
    days = await coach.active_days(db, user.id, user.timezone or "")
    from app.agents.service import MAIN
    from app.models import ChatSession

    # The goals whose conversation is on the Chat page; the others were planned in an agent's own chat.
    on_chat = {
        str(i) for i in (await db.execute(select(ChatSession.id).where(ChatSession.user_id == user.id, ChatSession.channel == MAIN))).scalars()
    }
    return {"goals": [{**(row := service.serialize(g)), "active_days": days.get(g.short_id, []), "on_chat_page": row["session_id"] in on_chat} for g in goals],
            "max_active": service.MAX_ACTIVE}  # fmt: skip


@router.post("")
async def add_goal(body: GoalIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        goal = await service.add_goal(
            db, user.id, body.text, source="user", plan=body.plan.model_dump() if body.plan else None, follow=True
        )
    except service.GoalError as exc:
        raise HTTPException(400, str(exc)) from exc
    return service.serialize(goal)


@router.patch("/{short_id}")
async def update_goal(
    short_id: str, body: GoalPatch, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    try:
        goal = await service.update_goal(
            db,
            user.id,
            short_id,
            text=body.text,
            status=body.status,
            plan=body.plan.model_dump() if body.plan else None,
        )
    except service.GoalError as exc:
        raise HTTPException(404 if "No goal" in str(exc) else 400, str(exc)) from exc
    return service.serialize(goal)


@router.get("/{short_id}/detail")
async def goal_detail(short_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    goal = await service.get_goal(db, user.id, short_id)
    if goal is None:
        raise HTTPException(404, "Goal not found")
    return await coach.detail(db, user, goal)


class CheckInsIn(BaseModel):
    on: bool


@router.post("/{short_id}/check-ins")
async def goal_check_ins(short_id: str, body: CheckInsIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return service.serialize(await coach.set_check_ins(db, user.id, short_id, body.on))
    except service.GoalError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/{short_id}")
async def remove_goal(short_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from sqlalchemy import delete
    from app.models import LoopNote

    goal = await service.get_goal(db, user.id, short_id)
    if goal is None:
        raise HTTPException(404, "Goal not found")
    was, goal.status = goal.status, "retired"
    await coach.status_changed(db, goal, was)  # its routines and reminders stop with it
    await db.flush()
    await db.execute(delete(LoopNote).where(LoopNote.user_id == user.id, LoopNote.goal_id == goal.short_id))
    await db.delete(goal)
    await db.commit()
    return {"removed": True}


# ---------------------------------------------------------------- one goal per conversation (docs/GOALS.md)


class ThreadGoalIn(BaseModel):
    objective: str
    budget_tokens: int | None = None


class ThreadGoalPatch(BaseModel):
    status: str | None = None
    budget_tokens: int | None = None


async def _own_session(db: AsyncSession, user: User, session_id: uuid.UUID) -> None:
    from app.models import ChatSession

    sess = await db.get(ChatSession, session_id)
    if sess is None or sess.user_id != user.id:
        raise HTTPException(404, "Unknown conversation")


@router.get("/thread/{session_id}")
async def get_thread_goal(
    session_id: uuid.UUID, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    await _own_session(db, user, session_id)
    return {"goal": thread.serialize(await thread.get(db, user.id, session_id))}


@router.put("/thread/{session_id}")
async def set_thread_goal(
    session_id: uuid.UUID, body: ThreadGoalIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    await _own_session(db, user, session_id)
    try:
        goal = await thread.set_goal(db, user.id, session_id, body.objective, body.budget_tokens)
    except thread.ThreadGoalError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"goal": thread.serialize(goal)}


@router.patch("/thread/{session_id}")
async def change_thread_goal(
    session_id: uuid.UUID, body: ThreadGoalPatch, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    await _own_session(db, user, session_id)
    try:
        goal = await thread.change(db, user.id, session_id, status=body.status, budget_tokens=body.budget_tokens)
    except thread.ThreadGoalError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"goal": thread.serialize(goal)}


@router.delete("/thread/{session_id}")
async def clear_thread_goal(
    session_id: uuid.UUID, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    await _own_session(db, user, session_id)
    return {"cleared": await thread.clear(db, user.id, session_id)}


# ---------------------------------------------------------------- task board per conversation (docs/GOALS.md)


class CardIn(BaseModel):
    title: str
    status: str = "todo"
    plan: str | None = None
    acceptance: str | None = None
    assignee: str | None = None
    notes: str | None = None


class CardPatch(BaseModel):
    title: str | None = None
    status: str | None = None
    position: int | None = None
    plan: str | None = None
    acceptance: str | None = None
    assignee: str | None = None
    notes: str | None = None
    evidence: str | None = None


@router.get("/board/{session_id}")
async def list_cards(session_id: uuid.UUID, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    await _own_session(db, user, session_id)
    cards = await board.list_cards(db, user.id, session_id)
    return {"cards": [board.serialize(c) for c in cards], "statuses": list(board.STATUSES)}


@router.post("/board/{session_id}")
async def add_card(
    session_id: uuid.UUID, body: CardIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    await _own_session(db, user, session_id)
    try:
        card = await board.add_card(db, user.id, session_id, body.title, status=body.status, created_by="user",
                                    **body.model_dump(exclude={"title", "status"}))  # fmt: skip
    except board.BoardError as exc:
        raise HTTPException(400, str(exc)) from exc
    return board.serialize(card)


@router.patch("/board/{session_id}/{card_id}")
async def update_card(
    session_id: uuid.UUID,
    card_id: str,
    body: CardPatch,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    await _own_session(db, user, session_id)
    try:
        card = await board.update_card(db, user.id, session_id, card_id, by="user", **body.model_dump())
    except board.BoardError as exc:
        raise HTTPException(404 if "No card" in str(exc) else 400, str(exc)) from exc
    return board.serialize(card)


@router.delete("/board/{session_id}/{card_id}")
async def delete_card(
    session_id: uuid.UUID, card_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    await _own_session(db, user, session_id)
    if not await board.delete_card(db, user.id, session_id, card_id):
        raise HTTPException(404, "No such card")
    return {"deleted": True}


# ---------------------------------------------------------------- the background loop (docs/GOALS.md)


class LoopPatch(BaseModel):
    enabled: bool | None = None


class NotePatch(BaseModel):
    status: str


@router.get("/loop")
async def loop_status(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from sqlalchemy import select

    from app.models import LoopNote, LoopState

    state = await db.get(LoopState, user.id)
    notes = (
        await db.execute(
            select(LoopNote).where(LoopNote.user_id == user.id, LoopNote.kind.in_(("note", "escalate")),
                                   LoopNote.status != "dismissed").order_by(LoopNote.created_at.desc()).limit(20)
        )
    ).scalars().all()  # fmt: skip
    return {"state": loop.serialize_state(state), "notes": [loop.serialize_note(n) for n in notes]}


@router.patch("/loop/settings")
async def loop_settings(body: LoopPatch, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.models import LoopState

    if body.enabled is not None:
        await db.execute(
            pg_insert(LoopState).values(user_id=user.id, enabled=body.enabled, settings={}, ticks=0, error="")
            .on_conflict_do_update(index_elements=["user_id"], set_={"enabled": body.enabled})
        )  # fmt: skip
        await db.commit()
    return {"state": loop.serialize_state(await db.get(LoopState, user.id, populate_existing=True))}


@router.post("/loop/run")
async def loop_run_now(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Check now (at most once a minute). Same rules as the timed tick: notes and plan cards only."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.db import SessionLocal
    from app.models import LoopState

    await db.execute(pg_insert(LoopState).values(user_id=user.id, enabled=True, settings={}, ticks=0, error="")
                     .on_conflict_do_nothing(index_elements=["user_id"]))  # fmt: skip
    await db.commit()
    out = await loop.tick_user(SessionLocal, user.id, force=True)
    if not out.get("ran"):
        raise HTTPException(429, "A check just ran, or the loop is off. Try again in a minute.")
    return out


@router.patch("/loop/notes/{note_id}")
async def loop_note(
    note_id: int, body: NotePatch, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    from app.models import LoopNote

    if body.status not in ("seen", "dismissed"):
        raise HTTPException(400, "Status is seen or dismissed.")
    note = await db.get(LoopNote, note_id)
    if note is None or note.user_id != user.id:
        raise HTTPException(404, "No such note")
    note.status = body.status
    await db.commit()
    return loop.serialize_note(note)


# ---------------------------------------------------------------- the morning briefing (docs/GOALS.md)


class BriefingSettings(BaseModel):
    on: bool | None = None
    time: str | None = None
    channel: bool | None = None


@router.get("/briefing")
async def get_briefing(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Today's briefing (or the latest), and the settings. Opening it turns the briefing on for this user."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.models import LoopState

    await db.execute(pg_insert(LoopState).values(user_id=user.id, enabled=True, settings={}, ticks=0, error="")
                     .on_conflict_do_nothing(index_elements=["user_id"]))  # fmt: skip
    await db.commit()
    state = await db.get(LoopState, user.id)
    return {
        "briefing": briefing.serialize(await briefing.latest(db, user.id)),
        "settings": briefing.settings_of(state),
        "has_channel": await briefing.has_channel(db, user.id),
        "timezone": user.timezone or "Asia/Kolkata",
    }


@router.patch("/briefing/settings")
async def briefing_settings(
    body: BriefingSettings, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)
):
    try:
        return {"settings": await briefing.save_settings(db, user.id, on=body.on, time=body.time, channel=body.channel)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/briefing/run")
async def briefing_now(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Write a briefing now and show it (it isn't sent to WhatsApp; only the morning one is). Once a minute at most."""
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    prev = await briefing.latest(db, user.id)
    if prev is not None and prev.created_at and now - prev.created_at < timedelta(minutes=1):
        return {"briefing": briefing.serialize(prev)}
    note = await briefing.make(db, user, now, calendar=loop.calendar_next_day)
    return {"briefing": briefing.serialize(note)}


# ---------------------------------------------------------------- goal reflect (docs/GOALS.md)


@router.get("/proposals")
async def list_proposals(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Open reflect suggestions to finish, retire or reword a goal (suggested new goals are proposed goals)."""
    from sqlalchemy import select

    from app.models import LoopNote

    notes = (
        await db.execute(
            select(LoopNote).where(LoopNote.user_id == user.id, LoopNote.kind == "reflect", LoopNote.status == "new")
            .order_by(LoopNote.created_at.desc()).limit(10)
        )
    ).scalars().all()  # fmt: skip
    texts = {g.short_id: g.text for g in await service.list_goals(db, user.id)}
    return {"proposals": [reflect.serialize(n, texts.get((n.data or {}).get("goal", ""), "")) for n in notes
                          if (n.data or {}).get("goal") in texts]}  # fmt: skip


@router.post("/proposals/{note_id}/accept")
async def accept_proposal(note_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return {"goal": await reflect.accept(db, user.id, note_id)}
    except service.GoalError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/proposals/{note_id}/dismiss")
async def dismiss_proposal(note_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from app.models import LoopNote

    note = await db.get(LoopNote, note_id)
    if note is None or note.user_id != user.id or note.kind != "reflect":
        raise HTTPException(404, "No such suggestion")
    note.status = "dismissed"
    await db.commit()
    return {"dismissed": True}


@router.post("/reflect")
async def reflect_now(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Suggest goal changes now (at most every 10 minutes). Nothing changes until the user accepts a suggestion."""
    from datetime import datetime, timezone

    from sqlalchemy import select
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.models import LoopState

    now = datetime.now(timezone.utc)
    await db.execute(pg_insert(LoopState).values(user_id=user.id, enabled=True, settings={}, ticks=0, error="")
                     .on_conflict_do_nothing(index_elements=["user_id"]))  # fmt: skip
    state = (await db.execute(select(LoopState).where(LoopState.user_id == user.id).with_for_update())).scalar_one()
    last = (state.settings or {}).get("reflect_now_at")
    try:
        if last and now - datetime.fromisoformat(last) < reflect.ON_DEMAND_GAP:
            await db.rollback()
            raise HTTPException(429, "Suggestions were made a few minutes ago. Try again later.")
    except ValueError:
        pass
    state.settings = {**(state.settings or {}), "reflect_now_at": now.isoformat()}
    await db.commit()
    try:
        return await reflect.run(db, user, now)
    except ValueError as exc:
        raise HTTPException(502, f"Couldn't make suggestions now: {exc}") from exc
