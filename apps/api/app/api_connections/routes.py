"""/api/api-connections: saved HTTP APIs for agents (docs/AGENT_BUILDER.md "API connections")."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api_connections import service
from app.db import get_db
from app.deps import current_user
from app.models import User

router = APIRouter(prefix="/api-connections", tags=["api-connections"])


@router.get("")
async def list_connections(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return {"connections": [service.serialize(r) for r in await service.list_for(db, user)], "methods": list(service.METHODS)}


@router.post("")
async def create_connection(body: dict = Body(...), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        row = await service.save(db, user, body)
    except service.ApiError as exc:
        raise HTTPException(400, str(exc)) from exc
    return service.serialize(row)


@router.patch("/{conn_id}")
async def update_connection(conn_id: str, body: dict = Body(...), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        row = await service.get_owned(db, user, conn_id)
        row = await service.save(db, user, body, row)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except service.ApiError as exc:
        raise HTTPException(400, str(exc)) from exc
    return service.serialize(row)


@router.delete("/{conn_id}")
async def delete_connection(conn_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        row = await service.get_owned(db, user, conn_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    await db.delete(row)
    await db.commit()
    return {"ok": True}


@router.post("/{conn_id}/test")
async def test_connection(conn_id: str, body: dict = Body(default={}), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Try a GET on a path, so the user can check the URL and auth. Only GET: a test never changes anything."""
    try:
        row = await service.get_owned(db, user, conn_id)
        out = await service.send(row, "GET" if "GET" in (row.allowed_methods or []) else "HEAD", str(body.get("path") or "/"))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except service.ApiError as exc:
        return {"ok": False, "error": str(exc)}
    preview = out.get("body")
    if not isinstance(preview, str):
        import json

        preview = json.dumps(preview, indent=2)[:2000]
    return {"ok": out["ok"], "status": out["status"], "content_type": out["content_type"], "preview": (preview or "")[:2000]}
