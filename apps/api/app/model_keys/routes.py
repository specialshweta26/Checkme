"""The Models page: a user's own model keys and the model their agents use. Keys go in, never come back out."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.model_keys import service
from app.models import User

router = APIRouter(prefix="/models", tags=["models"])


class KeyIn(BaseModel):
    provider: str
    api_key: str
    label: str = ""
    base_url: str = ""


class ChoiceIn(BaseModel):
    key_id: str | None = None
    model: str = ""
    agent_id: str | None = None  # one agent's own model; none = the user's default
    tier: str = ""  # OpenAI processing tier: "" (Standard) | flex | priority (Fast) | ultrafast
    reasoning: str = ""  # "" (Default) | none | low | medium | high: for any model, Lumio's own included


def _refused(exc: service.ModelKeyError) -> HTTPException:
    return HTTPException(400, str(exc))


@router.get("")
async def overview(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return await service.overview(db, user)


@router.post("/keys")
async def add_key(body: KeyIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await service.add_key(db, user, body.provider, body.api_key, body.label, body.base_url)
    except service.ModelKeyError as exc:
        raise _refused(exc) from exc


@router.post("/keys/{key_id}/check")
async def recheck(key_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await service.recheck(db, user, key_id)
    except service.ModelKeyError as exc:
        raise _refused(exc) from exc


@router.delete("/keys/{key_id}")
async def remove_key(key_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        await service.remove_key(db, user, key_id)
    except service.ModelKeyError as exc:
        raise _refused(exc) from exc
    return await service.overview(db, user)


@router.put("/choices/{purpose}")
async def choose(purpose: str, body: ChoiceIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await service.choose(db, user, purpose, body.key_id, body.model, body.agent_id, body.tier, body.reasoning)
    except service.ModelKeyError as exc:
        raise _refused(exc) from exc


class MediaChoiceIn(BaseModel):
    kind: str
    key: str = ""  # a saved key's id, "lumio", or "" for automatic
    model: str = ""


@router.get("/media")
async def media_options(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Who makes images and videos for this user, and what each of their keys can use (docs/MEDIA.md)."""
    import asyncio

    from app.media import models, providers, sources

    for kind in providers.KINDS:  # read the lists at the same time; options() then finds them in the cache
        await asyncio.gather(*(models.listed(s.base_url, s.key) for s in await sources.own(db, user, kind)))
    return {kind: await sources.options(db, user, kind) for kind in providers.KINDS}


@router.put("/media")
async def choose_media(body: MediaChoiceIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from app.media import sources

    try:
        await sources.choose(db, user, body.kind, body.key, body.model)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {body.kind: await sources.options(db, user, body.kind)}


@router.post("/media/try")
async def try_image(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """One small, low-quality image, made exactly as the agents make them, so a problem shows here with its fix."""
    from types import SimpleNamespace

    from app.agent import meter
    from app.cache import rate_limited
    from app.media import tools

    if await rate_limited(f"media-try:{user.id}", 5):
        raise HTTPException(429, "Too many tries. Wait a minute.")
    if await meter.over_user_cap(db, user):
        raise HTTPException(429, meter.CAP_MESSAGE)
    ctx = SimpleNamespace(user=user, db=db, agent=None, attachments=[], pending=[], confirmations=[], progress=None)
    with meter.metered(user.id, "chat"):
        out = await tools.generate_image(ctx, "A small paper boat on a calm lake at sunrise, soft colours", "1024x1024", "low")
    if not out.get("ok"):
        raise HTTPException(502, " ".join(x for x in (out.get("error") or "That needs your approval in a chat.", out.get("fix")) if x)[:900])
    return {"image": ctx.attachments[0], "model": out["model"], "cost_usd": out["cost_usd"], "paid_by": out["paid_by"], "fix": out.get("fix", "")}
