"""Memoryx as a memory provider for agents (docs/ORG_KNOWLEDGE.md "Memory provider").

The user picks a default provider and may override it per agent: Lumio (built-in) or one of their linked Memoryx
knowledge bases. An agent on Memoryx:

- **recalls** Memoryx's prompt-ready context for the user (`POST /context`) before each reply, next to Lumio's own
  memory. It waits at most RECALL_TIMEOUT_S; slow or down means the reply uses Lumio's memory alone.
- **captures** each finished chat turn (`POST /memories` with `messages`, `infer`, `async`), so Memoryx extracts
  lasting facts, preferences and commitments in its own way.
- **saves** what the user explicitly asks to remember (`content`, stored as said).
- **forgets** what the user asks to forget, by searching for it and deleting the matches.

Lumio's own memory is always kept as well, so turning Memoryx off or losing it loses nothing. Memories are the user's
(`userId` = the Lumio user id, kept apart per user by Memoryx's service keys) and shared by all of their agents that
use the same knowledge base, as in Lumio. A personal key ignores `userId` and acts as whoever made it, so it is only
used on that person's own link, and account deletion never erases through it (`service.acts_as`). Writes run in the background and never delay or fail a reply.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KnowledgeBase, MemoryProvider, User, WorkspaceAgent
from app.org_knowledge import service
from app.security import encrypt

log = logging.getLogger(__name__)

LUMIO = "lumio"
MEMORYX = "memoryx"
RECALL_TIMEOUT_S = 2.5
RECALL_TOKENS = 700
MAX_TURN_CHARS = 6000
_TASKS: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    """Run a write in the background; keep a reference so it isn't collected mid-flight."""
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()
        return
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def _uuid(value: Any) -> uuid.UUID | None:
    if value is None or value == "":
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


async def _rows(db: AsyncSession, user: User) -> list[MemoryProvider]:
    return list((await db.execute(select(MemoryProvider).where(MemoryProvider.user_id == user.id))).scalars().all())


def _value(row: MemoryProvider | None) -> str:
    """"" (use the default), "lumio" or a knowledge base id."""
    if row is None:
        return ""
    if row.provider == MEMORYX and row.knowledge_base_id:
        return str(row.knowledge_base_id)
    return LUMIO


async def choices(db: AsyncSession, user: User) -> dict:
    rows = await _rows(db, user)
    default = next((r for r in rows if r.agent_id is None), None)
    return {"default": _value(default) or LUMIO, "agents": {str(r.agent_id): _value(r) for r in rows if r.agent_id is not None}}


async def set_choice(db: AsyncSession, user: User, agent_id: Any, value: str) -> None:
    """Set the default (agent_id None) or one agent's provider. value: "" (agent: use the default), "lumio", or the id
    of a knowledge base this user can read."""
    aid = _uuid(agent_id)
    if agent_id not in (None, "") and aid is None:
        raise service.KnowledgeError("No such agent.")
    if aid is not None:
        agent = await db.get(WorkspaceAgent, aid)
        if agent is None or agent.user_id != user.id:
            raise service.KnowledgeError("No such agent.")
    value = str(value or "").strip()
    kb_id = None
    if value not in ("", LUMIO):
        kb_id = _uuid(value)
        allowed = {r.id for r, _ in await service.visible(db, user)}
        if kb_id is None or kb_id not in allowed:
            raise service.KnowledgeError("Pick one of your knowledge bases.")
    rows = [r for r in await _rows(db, user) if r.agent_id == aid]
    row = rows[0] if rows else None
    for extra in rows[1:]:
        await db.delete(extra)
    if aid is not None and value == "":
        if row is not None:
            await db.delete(row)
    else:
        if row is None:
            row = MemoryProvider(user_id=user.id, agent_id=aid)
            db.add(row)
        row.provider = MEMORYX if kb_id else LUMIO
        row.knowledge_base_id = kb_id
    await db.commit()


NEEDED = {"memory:read": "Read memory", "memory:write": "Write memory"}


async def connect(db: AsyncSession, user: User, body: dict, *, transport=None) -> dict:
    """Set Memoryx up as the user's memory in one step: check the address and key, link the project and make it the
    default for all of their agents. Nothing is stored unless every check passes.

    With ``team_id``, a team owner or admin links it for the team instead: every member's agents read its team notes and
    company facts. Nobody's own memory moves there; each member chooses that for themselves.

    Memoryx says what a key is, what it may do and which projects it opens, so the project is only asked for when there
    is more than one: then the answer is {"projects": [...]} and the caller sends ``project_id`` with the same key."""
    base_url = service.clean_base_url(body.get("base_url", ""))
    key = str(body.get("api_key") or "").strip()
    if not key:
        raise service.KnowledgeError("Paste a Memoryx service key.")
    if len(key) > 500 or any(c.isspace() for c in key):
        raise service.KnowledgeError("That doesn't look like a Memoryx key (they start with lwk_).")
    team_id = _uuid(body.get("team_id"))
    if body.get("team_id") and (team_id is None or (await service._roles(db, user)).get(team_id) not in service.MANAGERS):
        raise service.KnowledgeError("Only a team owner or admin can connect Memoryx for the team.")
    trial = KnowledgeBase(user_id=user.id, base_url=base_url, project_id="", key_enc=encrypt(key))  # never added to the session
    me = await service.call(trial, "GET", service.ME_PATH, transport=transport, prefix="")
    grant = me.get("key") if isinstance(me.get("key"), dict) else {}
    kind = grant.get("kind")
    if kind not in (service.SERVICE, service.PERSONAL):
        raise service.KnowledgeError("Memoryx didn't say what kind of key this is. Update Memoryx, or make a service key.")
    if team_id is not None and kind == service.PERSONAL:
        raise service.KnowledgeError(service.PERSONAL_TEAM_KEY)
    scopes = grant.get("scopes")  # None: the key may do everything
    missing = [label for scope, label in NEEDED.items() if isinstance(scopes, list) and scope not in scopes]
    if missing:
        raise service.KnowledgeError(f"This key can't be used for memory: it doesn't have {' or '.join(missing)}. Make one with Read memory and Write memory in Memoryx.")

    data = await service.call(trial, "GET", "/projects", transport=transport)
    projects = [{"id": str(p["id"]), "name": str(p.get("name") or p["id"])[:80]} for p in data.get("projects") or [] if isinstance(p, dict) and p.get("id")]
    if not projects:
        raise service.KnowledgeError("The key works, but it can't open any project. Create one in Memoryx, or check the key's project limits.")
    wanted = str(body.get("project_id") or "").strip()
    if not wanted and len(projects) > 1:
        return {"projects": projects}
    project = next((p for p in projects if p["id"] == wanted), None) if wanted else projects[0]
    if project is None:
        raise service.KnowledgeError("The key works, but it can't open that project. Pick another one.")

    # Connecting the same project again (a new key, say) updates the link instead of adding a second one.
    rows = [r for r, _ in await service.visible(db, user)]
    row = next((r for r in rows if r.team_id == team_id and r.base_url == base_url and r.project_id == project["id"]), None)
    link = {"base_url": base_url, "project_id": project["id"], "api_key": key, "enabled": True}
    row = await service.save(db, user, link if row is not None else {**link, "name": project["name"], **({"team_id": str(team_id)} if team_id else {})}, row)
    await service.test(db, row, transport=transport)  # records on the link that it worked, and clears an old problem
    if team_id is None:
        await set_choice(db, user, None, str(row.id))
    return {"connected": str(row.id), "personal_key": kind == service.PERSONAL, "team": team_id is not None,
            "documents": not isinstance(scopes, list) or "knowledge:read" in scopes, **await choices(db, user)}  # fmt: skip


async def provider_for(db: AsyncSession, user: User, agent_id: Any = None) -> KnowledgeBase | None:
    """The Memoryx knowledge base this agent's memory also goes to, or None for Lumio only. A knowledge base that was
    unlinked, turned off or is no longer readable falls back to Lumio."""
    rows = await _rows(db, user)
    if not rows:
        return None
    aid = _uuid(agent_id)
    row = next((r for r in rows if aid is not None and r.agent_id == aid), None) or next((r for r in rows if r.agent_id is None), None)
    if row is None or row.provider != MEMORYX or not row.knowledge_base_id:
        return None
    for kb, _ in await service.visible(db, user):
        if kb.id == row.knowledge_base_id:
            return kb if kb.enabled and kb.key_enc else None
    return None


async def _safe(db: AsyncSession, user: User, agent_id: Any) -> KnowledgeBase | None:
    try:
        return await provider_for(db, user, agent_id)
    except Exception:  # noqa: BLE001 - memory must never fail because the provider lookup did
        log.info("memory provider lookup failed", exc_info=True)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return None


async def _post(kb: KnowledgeBase, path: str, body: dict, *, transport=None) -> dict:
    return await service.call(kb, "POST", f"/projects/{kb.project_id}{path}", body, transport=transport)


async def _write(kb: KnowledgeBase, user: User, body: dict, *, transport=None) -> None:
    who = await service.acts_as(kb, user, transport=transport)
    if who is None:
        raise service.KnowledgeError("the key can't keep this user's memories apart; link it with a service key")
    await _post(kb, "/memories", {**who, **body}, transport=transport)


async def _quiet(coro, what: str) -> None:
    try:
        await coro
    except Exception as exc:  # noqa: BLE001 - a background write is best effort; Lumio's own copy is kept
        log.warning("memoryx %s skipped: %s", what, exc)


async def recall(db: AsyncSession, user: User, agent_id: Any, query: str, *, kb: KnowledgeBase | None = None, transport=None) -> str:
    """Memoryx's context for this user and question, or "" (not used, slow, down or empty)."""
    kb = kb or await _safe(db, user, agent_id)
    q = " ".join(str(query or "").split())[:1000]
    if kb is None or not q:
        return ""

    async def ask() -> dict:
        who = await service.acts_as(kb, user, transport=transport)
        return {} if who is None else await _post(kb, "/context", {**who, "query": q, "maxTokens": RECALL_TOKENS}, transport=transport)

    try:
        data = await asyncio.wait_for(ask(), RECALL_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - answer with Lumio's memory alone
        log.info("memoryx recall skipped: %s", type(exc).__name__)
        return ""
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    text = str(result.get("context") or "").strip()
    return text[:6000]


def merge(local: str, remote: str, name: str) -> str:
    """Lumio's memory followed by the Memoryx lines it doesn't already have."""
    if not remote:
        return local
    seen = (local or "").lower()
    lines = [ln for ln in remote.splitlines() if ln.strip() and ln.strip().lower() not in seen]
    if not lines:
        return local
    return ((local + "\n\n") if local else "") + f"From {name} (Memoryx)\n" + "\n".join(lines)


async def capture_turn(db: AsyncSession, user: User, agent_id: Any, user_text: str, reply: str, session_id: Any = None, *,
                       wait: bool = False, transport=None) -> None:
    """Send one finished turn to Memoryx to extract memories from, in the background."""
    kb = await _safe(db, user, agent_id)
    if kb is None or not (user_text or "").strip() or not (reply or "").strip():
        return
    body = {"messages": [{"role": "user", "content": user_text[:MAX_TURN_CHARS]},
                         {"role": "assistant", "content": reply[:MAX_TURN_CHARS]}],
            "infer": True, "async": True, "metadata": {"source": "lumio"}}  # fmt: skip
    if session_id:
        body["conversationId"] = str(session_id)
    work = _quiet(_write(kb, user, body, transport=transport), "capture")
    if wait:
        await work
    else:
        _spawn(work)


async def save(db: AsyncSession, user: User, agent_id: Any, text: str) -> None:
    """Something the user asked to remember, stored as said, in the background."""
    kb = await _safe(db, user, agent_id)
    content = " ".join(str(text or "").split())
    if kb is None or not content:
        return
    body = {"content": content[:4000], "infer": False, "metadata": {"source": "lumio"}}
    _spawn(_quiet(_write(kb, user, body), "save"))


async def forget(db: AsyncSession, user: User, agent_id: Any, text: str, *, transport=None, wait: bool = False) -> None:
    """Delete Memoryx memories of this user that contain `text`."""
    kb = await _safe(db, user, agent_id)
    needle = " ".join(str(text or "").split()).lower()
    if kb is None or len(needle) < 3:
        return

    async def run():
        who = await service.acts_as(kb, user, transport=transport)
        if who is None:
            return
        query = f"?userId={user.id}" if who else ""
        found = await _post(kb, "/memories/search", {**who, "query": needle, "limit": 20}, transport=transport)
        result = found.get("result") if isinstance(found.get("result"), dict) else found
        for m in (result.get("memories") or [])[:20]:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            body = str(m.get("memory") or m.get("content") or "").lower()
            if needle in body:
                await service.call(kb, "DELETE", f"/projects/{kb.project_id}/memories/{m['id']}{query}", transport=transport)

    if wait:
        await _quiet(run(), "forget")
    else:
        _spawn(_quiet(run(), "forget"))


async def erase_user(db: AsyncSession, user: User, *, transport=None) -> None:
    """Before an account is deleted: erase the user's memories in every Memoryx project they used as a provider.

    Only through a service key: a personal key would erase everything its owner has in the project, and on the user's own
    link that is their Memoryx account, which outlives their Lumio one."""
    try:
        ids = {r.knowledge_base_id for r in await _rows(db, user) if r.provider == MEMORYX and r.knowledge_base_id}
        for kb, _ in await service.visible(db, user):
            if kb.id in ids and await service.key_kind(kb, transport=transport) == service.SERVICE:
                await _quiet(service.call(kb, "DELETE", f"/projects/{kb.project_id}/memories?userId={user.id}", transport=transport), "erase")
    except Exception:  # noqa: BLE001 - deleting the account must go ahead
        log.info("memoryx erase skipped", exc_info=True)
