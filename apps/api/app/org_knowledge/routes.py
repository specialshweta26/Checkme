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


@router.get("/{kb_id}/brain")
async def brain_view(kb_id: str, q: str = "", user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """What Memoryx remembers about you, the graph facts around those topics (or `q`), and wiki pages about them."""
    from app.org_knowledge import brain

    try:
        row = await service.get_visible(db, user, kb_id)
    except LookupError as exc:
        _fail(exc)
    return await brain.brain(row, user, q)


@router.delete("/{kb_id}/memories/{memory_id}")
async def delete_memory(kb_id: str, memory_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Delete one of your own memories in this Memoryx project."""
    from app.org_knowledge import brain

    try:
        row = await service.get_visible(db, user, kb_id)
        await brain.delete_memory(row, user, memory_id)
    except (LookupError, service.KnowledgeError) as exc:
        _fail(exc)
    return {"ok": True}


@router.get("/{kb_id}/shared")
async def shared_memory(kb_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """The team's notes and the company's approved facts in this Memoryx project."""
    from app.org_knowledge import shared

    try:
        return await shared.listing(db, user, await service.get_visible(db, user, kb_id))
    except (LookupError, service.KnowledgeError) as exc:
        _fail(exc)


@router.post("/{kb_id}/shared")
async def share(kb_id: str, body: dict = Body(...), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Add a team note, or propose a company fact: {"text": "…", "level": "team" | "company"}."""
    from app.org_knowledge import shared

    try:
        row = await service.get_visible(db, user, kb_id)
        return await shared.add(db, user, row, str(body.get("text") or ""), str(body.get("level") or ""))
    except (LookupError, service.KnowledgeError) as exc:
        _fail(exc)


@router.delete("/{kb_id}/shared/{memory_id}")
async def unshare(kb_id: str, memory_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Remove a team note: whoever added it, or a team owner or admin."""
    from app.org_knowledge import shared

    try:
        await shared.remove(db, user, await service.get_visible(db, user, kb_id), memory_id)
    except (LookupError, PermissionError, service.KnowledgeError) as exc:
        _fail(exc)
    return {"ok": True}


providers_router = APIRouter(prefix="/memory-providers", tags=["memory-providers"])


@providers_router.get("")
async def get_providers(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Where agents' memory is kept: the default and each agent's choice ("" = default, "lumio", or a knowledge base)."""
    from app.models import WorkspaceAgent
    from app.org_knowledge import agent_memory

    agents = (await db.execute(select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id).order_by(WorkspaceAgent.created_at))).scalars().all()
    teams = await _team_names(db, user)
    options = [{"id": str(r.id), "name": r.name, "team_name": teams.get(r.team_id, ("", ""))[0], "enabled": r.enabled}
               for r, _ in await service.visible(db, user)]  # fmt: skip
    return {
        **await agent_memory.choices(db, user),
        "agent_list": [{"id": str(a.id), "name": a.name} for a in agents if not getattr(a, "archived", False)],
        "options": options,
    }


@providers_router.put("")
async def set_providers(body: dict = Body(...), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Body: {"default": "lumio" | kb id} and/or {"agents": {agent id: "" | "lumio" | kb id}}."""
    from app.org_knowledge import agent_memory

    try:
        if "default" in body:
            await agent_memory.set_choice(db, user, None, str(body.get("default") or agent_memory.LUMIO))
        for agent_id, value in list((body.get("agents") or {}).items())[:50]:
            await agent_memory.set_choice(db, user, agent_id, str(value or ""))
    except service.KnowledgeError as exc:
        _fail(exc)
    return await agent_memory.choices(db, user)


@providers_router.post("/connect")
async def connect_provider(body: dict = Body(...), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """One-step setup: {"base_url", "api_key", "project_id"?, "team_id"?}. Checks the key, links the project for this user and makes
    it their default memory. Answers {"projects": [...]}, with nothing stored, when the user has to pick one."""
    from app.org_knowledge import agent_memory

    try:
        return await agent_memory.connect(db, user, body)
    except service.KnowledgeError as exc:
        _fail(exc)
