"""GET /api/digest: the Daily Digest page (docs/DIGEST.md). The calendar comes separately: it is read from the user's
connected calendars, which can take seconds, and the rest of the page shouldn't wait for it."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.digest import service
from app.models import User

router = APIRouter(prefix="/digest", tags=["digest"])
CALENDAR_TIMEOUT_S = 25.0


@router.get("")
async def digest(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from app.today.routes import load_board

    return await service.build(db, user, await load_board(db, user), datetime.now(timezone.utc))


@router.get("/schedule")
async def schedule(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Today's and tomorrow's events from every connected calendar, soonest first."""
    from app.meetings import service as meetings

    try:
        events, connected, sources = await asyncio.wait_for(meetings.upcoming(db, user, hours=48), CALENDAR_TIMEOUT_S)
    except (asyncio.TimeoutError, TimeoutError):
        raise HTTPException(504, "Your calendar is taking too long to answer. Try again in a minute.") from None
    return {"events": service.events_view(events), "connected": connected, "problems": [s["name"] for s in sources if not s.get("ok")]}


@router.post("/todo/{kind}/{item_id}/done")
async def finish(kind: str, item_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    if not await service.finish(db, user.id, kind, item_id):
        raise HTTPException(404, "That's already done, or it isn't on your list.")
    return {"done": True}
