"""/api/needs: one list of everything that waits for the user (docs/NEEDS_YOU.md)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.models import User
from app.needs import service

router = APIRouter(prefix="/needs", tags=["needs"])


class LaterIn(BaseModel):
    id: str


@router.get("")
async def needs(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return await service.listing(db, user)


@router.get("/count")
async def count(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return {"count": service.waiting(await service.items(db, user))}


@router.post("/later")
async def later(body: LaterIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return {"until": (await service.later(db, user, body.id)).isoformat()}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
