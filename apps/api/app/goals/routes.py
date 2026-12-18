"""/api/goals: the user's long-term goals (docs/GOALS.md)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.goals import service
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
