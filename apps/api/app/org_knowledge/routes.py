"""/api/knowledge-bases: link Memoryx projects as organisation knowledge (docs/ORG_KNOWLEDGE.md)."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.models import Team, TeamMember, User
from app.org_knowledge import service

router = APIRouter(prefix="/knowledge-bases", tags=["knowledge-bases"])


async def _team_names(db: AsyncSession, user: User) -> dict:
    rows = (await db.execute(select(Team.id, Team.name, TeamMember.role).join(TeamMember, TeamMember.team_id == Team.id)
                             .where(TeamMember.user_id == user.id))).all()  # fmt: skip
    return {tid: (name, role) for tid, name, role in rows}


@router.get("")
async def list_bases(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    teams = await _team_names(db, user)
    rows = [service.serialize(r, can_manage=m, team_name=teams.get(r.team_id, ("", ""))[0]) for r, m in await service.visible(db, user)]
    manageable = [{"id": str(tid), "name": name} for tid, (name, role) in teams.items() if role in service.MANAGERS]
    return {"knowledge_bases": rows, "teams": manageable}


def _fail(exc: Exception):
    if isinstance(exc, LookupError):
        raise HTTPException(404, str(exc)) from exc
    if isinstance(exc, PermissionError):
        raise HTTPException(403, str(exc)) from exc
    raise HTTPException(400, str(exc)) from exc


@router.post("")
async def create_base(body: dict = Body(...), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        row = await service.save(db, user, body)
    except service.KnowledgeError as exc:
        _fail(exc)
    out = service.serialize(row, can_manage=True)
    out["test"] = await service.test(db, row)
    return out


@router.patch("/{kb_id}")
async def update_base(kb_id: str, body: dict = Body(...), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        row = await service.get_manageable(db, user, kb_id)
        row = await service.save(db, user, {k: v for k, v in body.items() if k != "team_id"}, row)
    except (LookupError, PermissionError, service.KnowledgeError) as exc:
        _fail(exc)
    return service.serialize(row, can_manage=True)


@router.delete("/{kb_id}")
async def delete_base(kb_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        row = await service.get_manageable(db, user, kb_id)
    except (LookupError, PermissionError) as exc:
        _fail(exc)
    await db.delete(row)
    await db.commit()
    service._CACHE.clear()
    return {"ok": True}


@router.post("/{kb_id}/test")
async def test_base(kb_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        row = await service.get_visible(db, user, kb_id)
    except LookupError as exc:
        _fail(exc)
    return await service.test(db, row)


@router.post("/{kb_id}/search")
async def search_base(kb_id: str, body: dict = Body(...), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Try a question from the page, to see what agents would get."""
    from app.agent import meter

    try:
        row = await service.get_visible(db, user, kb_id)
        out = await service.search(db, row, str(body.get("query") or ""))
    except (LookupError, service.KnowledgeError) as exc:
        _fail(exc)
    meter.count("knowledge:searches", 1, user_id=user.id, feature="knowledge")
    return out
