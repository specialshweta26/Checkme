"""/api/knowledge-bases: link Memoryx projects as organisation knowledge (docs/ORG_KNOWLEDGE.md)."""

from __future__ import annotations

import uuid
from html import escape

from fastapi import APIRouter, Body, Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_db
from app.deps import current_user, optional_user
from app.models import Team, TeamMember, User
from app.org_knowledge import service, sign_in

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
    used = (row.base_url, row.key_enc)
    await db.delete(row)
    await db.commit()
    service._CACHE.clear()
    await sign_in.release(db, *used)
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
        "memoryx_url": get_settings().memoryx_url,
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


@providers_router.post("/sign-in")
async def start_sign_in(body: dict = Body(...), user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Connect by signing in to Memoryx: {"base_url", "team_id"?} -> {"url": open it, "attempt": ask about it below}."""
    try:
        return await sign_in.start(db, user, body)
    except service.KnowledgeError as exc:
        _fail(exc)


def _page(title: str, text: str, form: str = "", status: int = 200) -> HTMLResponse:
    """A small page for a browser that isn't signed in to Lumio. ``text`` and ``form`` are HTML."""
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title><style>:root{{color-scheme:light dark}}body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:16px;box-sizing:border-box;font:16px/1.5 system-ui,sans-serif}}
main{{max-width:420px;overflow-wrap:anywhere}}h1{{font-size:20px}}button{{font:inherit;padding:10px 16px;border-radius:8px;border:1px solid;cursor:pointer;margin:0 8px 8px 0}}</style></head>
<body><main><h1>{escape(title)}</h1><p>{text}</p>{form}</main></body></html>""", status_code=status, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"})  # fmt: skip


@providers_router.get("/sign-in/callback")
async def signed_in(code: str = "", state: str = "", error: str = "", user: User | None = Depends(optional_user), db: AsyncSession = Depends(get_db)):
    """Where Memoryx sends the browser back to."""
    saved = await sign_in.waiting(state)
    if saved is None:
        return _page("Start again", escape(sign_in.EXPIRED), status=400)
    if (user is not None and str(user.id) == saved["user_id"]) or error:
        done = await sign_in.finish(db, state, code, error)
        if user is not None and str(user.id) == saved["user_id"]:
            return RedirectResponse(f"{get_settings().public_web_url.rstrip('/')}/knowledge?memoryx={done['attempt']}", status_code=303)
        return _page("Nothing was connected", "You can close this page and go back to Lumio.")
    owner = await db.get(User, uuid.UUID(saved["user_id"]))
    if owner is None:
        return _page("Start again", escape(sign_in.EXPIRED), status=400)
    hidden = f'<input type="hidden" name="state" value="{escape(state)}"><input type="hidden" name="code" value="{escape(code)}">'
    return _page("Connect to this Lumio account?", f"Your Memoryx project will be connected to the Lumio account <strong>{escape(owner.email or owner.display_name or '')}</strong>. "
                 "Continue only if that is your account and you just started this in Lumio.",
                 f'<form method="post" action="/api/memory-providers/sign-in/confirm">{hidden}<button name="go" value="yes">Connect</button><button name="go" value="no">Cancel</button></form>')  # fmt: skip


@providers_router.post("/sign-in/confirm")
async def confirm_sign_in(state: str = Form(""), code: str = Form(""), go: str = Form(""), db: AsyncSession = Depends(get_db)):
    try:
        done = await sign_in.finish(db, state, code, None if go == "yes" else "access_denied")
    except service.KnowledgeError as exc:
        return _page("Start again", escape(str(exc)), status=400)
    if done["result"].get("error"):
        return _page("Nothing was connected", escape(done["result"]["error"]) + " You can close this page and go back to Lumio.")
    return _page("Memoryx is connected", "You can close this page and go back to Lumio.")


@providers_router.get("/sign-in/{attempt}")
async def sign_in_outcome(attempt: str, user: User = Depends(current_user)):
    return await sign_in.outcome(user, attempt)
