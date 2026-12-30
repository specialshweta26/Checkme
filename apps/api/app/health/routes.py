"""The Health page (docs/HEALTH.md) and the one address a phone sends to."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import get_redis
from app.config import get_settings
from app.db import get_db
from app.deps import current_user
from app.health import service
from app.health.parse import HealthError, read
from app.models import User
from app.nudges.service import zone

router = APIRouter(prefix="/health-data", tags=["health"])
hook_router = APIRouter(prefix="/health-hooks", tags=["health"])

MAX_BYTES = 12 * 1024 * 1024
SENDS_PER_HOUR = 120


@router.get("")
async def show(days: int = 14, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    days = min(max(days, 1), 90)
    link, end = await service.link_of(db, user.id), service.today(user)
    since = end - timedelta(days=days - 1)
    return {
        "linked": link is not None,
        "last_at": link.last_at.isoformat() if link and link.last_at else None,
        "address": f"{get_settings().public_web_url.rstrip('/')}/api/health-hooks",
        "days": days,
        "today": end.isoformat(),
        "measures": await service.daily(db, user.id, since, end),
        "workouts": await service.workouts(db, user.id, since, end, 20),
    }


@router.post("/link")
async def link(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return {"key": await service.connect(db, user.id)}  # shown once: only its hash is stored


@router.delete("/link")
async def unlink(erase: bool = False, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    await service.disconnect(db, user.id, erase=erase)
    return {"linked": False}


def _key(request: Request) -> str:
    found = re.match(r"(?i)^bearer\s+(\S+)$", (request.headers.get("authorization") or "").strip())
    return found[1] if found else (request.headers.get("x-lumio-key") or "").strip()


@hook_router.post("")
async def receive(request: Request, db: AsyncSession = Depends(get_db)):
    """No session: the phone's key says whose data this is. It can add readings and nothing else."""
    user = await service.owner(db, _key(request))
    if user is None:
        raise HTTPException(401, "That key isn't linked. Make a new one on Lumio's Health page.")
    if user.stopped:
        raise HTTPException(403, "Lumio isn't working on this person's data right now, so nothing was saved.")
    redis, slot = get_redis(), f"health:sends:{user.id}:{datetime.now(timezone.utc):%Y%m%d%H}"
    sends = await redis.incr(slot)
    if sends == 1:
        await redis.expire(slot, 3600)
    if sends > SENDS_PER_HOUR:
        raise HTTPException(429, "Too many messages this hour. Send less often.")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, "Too much at once. Send daily totals, or fewer days at a time.")
        raw.extend(chunk)
    try:
        samples = read(json.loads(bytes(raw) or b"{}"), zone(user.timezone or ""), datetime.now(timezone.utc))
    except HealthError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise HTTPException(400, "Send JSON.") from exc
    return {"saved": await service.save(db, user.id, samples)}
