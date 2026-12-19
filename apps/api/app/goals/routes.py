"""/api/goals: the user's long-term goals (docs/GOALS.md)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.goals import board, service, thread
from app.models import User

router = APIRouter(prefix="/goals", tags=["goals"])


class GoalIn(BaseModel):
    text: str


class GoalPatch(BaseModel):
    text: str | None = None
    status: str | None = None


@router.get("")
async def list_goals(all: bool = False, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    statuses = None if all else ("active", "proposed")
    goals = await service.list_goals(db, user.id, statuses)
    return {"goals": [service.serialize(g) for g in goals], "max_active": service.MAX_ACTIVE}


@router.post("")
async def add_goal(body: GoalIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        goal = await service.add_goal(db, user.id, body.text, source="user")
    except service.GoalError as exc:
        raise HTTPException(400, str(exc)) from exc
    return service.serialize(goal)


@router.patch("/{short_id}")
async def update_goal(short_id: str, body: GoalPatch, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        goal = await service.update_goal(db, user.id, short_id, text=body.text, status=body.status)
    except service.GoalError as exc:
        raise HTTPException(404 if "No goal" in str(exc) else 400, str(exc)) from exc
    return service.serialize(goal)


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
async def get_thread_goal(session_id: uuid.UUID, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    await _own_session(db, user, session_id)
    return {"goal": thread.serialize(await thread.get(db, user.id, session_id))}


@router.put("/thread/{session_id}")
async def set_thread_goal(session_id: uuid.UUID, body: ThreadGoalIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    await _own_session(db, user, session_id)
    try:
        goal = await thread.set_goal(db, user.id, session_id, body.objective, body.budget_tokens)
    except thread.ThreadGoalError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"goal": thread.serialize(goal)}


@router.patch("/thread/{session_id}")
async def change_thread_goal(session_id: uuid.UUID, body: ThreadGoalPatch, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    await _own_session(db, user, session_id)
    try:
        goal = await thread.change(db, user.id, session_id, status=body.status, budget_tokens=body.budget_tokens)
    except thread.ThreadGoalError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"goal": thread.serialize(goal)}


@router.delete("/thread/{session_id}")
async def clear_thread_goal(session_id: uuid.UUID, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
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
async def add_card(session_id: uuid.UUID, body: CardIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    await _own_session(db, user, session_id)
    try:
        card = await board.add_card(db, user.id, session_id, body.title, status=body.status, created_by="user",
                                    **body.model_dump(exclude={"title", "status"}))  # fmt: skip
    except board.BoardError as exc:
        raise HTTPException(400, str(exc)) from exc
    return board.serialize(card)


@router.patch("/board/{session_id}/{card_id}")
async def update_card(session_id: uuid.UUID, card_id: str, body: CardPatch, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    await _own_session(db, user, session_id)
    try:
        card = await board.update_card(db, user.id, session_id, card_id, by="user", **body.model_dump())
    except board.BoardError as exc:
        raise HTTPException(404 if "No card" in str(exc) else 400, str(exc)) from exc
    return board.serialize(card)


@router.delete("/board/{session_id}/{card_id}")
async def delete_card(session_id: uuid.UUID, card_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    await _own_session(db, user, session_id)
    if not await board.delete_card(db, user.id, session_id, card_id):
        raise HTTPException(404, "No such card")
    return {"deleted": True}
