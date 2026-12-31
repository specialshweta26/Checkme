"""Linked Memoryx projects: the organisation brain (docs/ORG_KNOWLEDGE.md).

Memoryx (https://github.com/specialshweta26/Wiki_memory) is a separate service. Lumio only calls its agent API over
HTTPS with a service key, so no Memoryx code is part of Lumio. Each user's own memory stays in Lumio
(app/memory_engine); Memoryx holds what the company knows: documents compiled into a wiki, source passages with file
and page citations, and a knowledge graph with evidence.

A knowledge base belongs to a team (every member's agents may search it, team admins manage it) or, with no team, to
the user who linked it. Searches are reads only. What comes back is third-party content and reaches the model labelled
as data (app/agent/injection.py).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KnowledgeBase, TeamMember, User
from app.security import decrypt, encrypt

log = logging.getLogger(__name__)

AGENT_PATH = "/api/v1/agent"
ME_PATH = "/api/v1/auth/me"
SERVICE, PERSONAL = "service", "personal"  # the kinds of Memoryx key
PERSONAL_TEAM_KEY = ("This is a personal Memoryx key: it acts as the person who made it, so the whole team would share that person's "
                     "memories. Create a service key in Memoryx (Settings → API + MCP → Manage keys) and use that.")  # fmt: skip
TIMEOUT_S = 10.0
MAX_RESPONSE = 400_000
MAX_PER_OWNER = 10  # per user (personal) and per team
MAX_SEARCHED = 5  # knowledge bases one search fans out to
MANAGERS = ("owner", "admin")
_PROJECT = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")
_SLUG = re.compile(r"[^a-z0-9]+")


class KnowledgeError(ValueError):
    """A problem the user can act on; the text is shown as is."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def clean_base_url(raw: str) -> str:
    """The Memoryx address, e.g. https://memoryx.onrender.com. A pasted agent API URL is cut back to the host part."""
    url = str(raw or "").strip().rstrip("/")
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname:
        raise KnowledgeError("The Memoryx address must start with https:// and name a host.")
    if p.username or p.password:
        raise KnowledgeError("Put the key in the key field, not in the address.")
    if p.query or p.fragment:
        raise KnowledgeError("The address can't have a query (?…) or fragment (#…).")
    path = p.path.rstrip("/")
    if path.endswith(AGENT_PATH):
        path = path[: -len(AGENT_PATH)]
    return f"https://{p.netloc}{path}"


def clean_project(raw: str) -> str:
    value = str(raw or "").strip()
    if not _PROJECT.fullmatch(value):
        raise KnowledgeError("Paste the project's id from Memoryx (Projects → ID, like ws_…).")
    return value


def slug(name: str) -> str:
    return _SLUG.sub("-", (name or "").lower()).strip("-")[:40] or "knowledge"


def serialize(row: KnowledgeBase, *, can_manage: bool = False, team_name: str = "") -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "description": row.description or "",
        "base_url": row.base_url,
        "project_id": row.project_id,
        "team_id": str(row.team_id) if row.team_id else None,
        "team_name": team_name,
        "enabled": bool(row.enabled),
        "has_key": bool(row.key_enc),
        "last_ok_at": row.last_ok_at.isoformat() if row.last_ok_at else None,
        "last_error": row.last_error or "",
        "can_manage": can_manage,
    }


async def _roles(db: AsyncSession, user: User) -> dict[uuid.UUID, str]:
    rows = (await db.execute(select(TeamMember.team_id, TeamMember.role).where(TeamMember.user_id == user.id))).all()
    return {team_id: role for team_id, role in rows}


async def managed_team(db: AsyncSession, user: User, team_id: Any) -> uuid.UUID | None:
    """The team to connect Memoryx for, or None for the user themselves. Only its owner or an admin may."""
    if not team_id:
        return None
    try:
        wanted = uuid.UUID(str(team_id))
    except ValueError:
        wanted = None
    if wanted is None or (await _roles(db, user)).get(wanted) not in MANAGERS:
        raise KnowledgeError("Only a team owner or admin can connect Memoryx for the team.")
    return wanted


async def visible(db: AsyncSession, user: User) -> list[tuple[KnowledgeBase, bool]]:
    """Knowledge bases this user's agents may search, each with whether the user may change it."""
    roles = await _roles(db, user)
    cond = (KnowledgeBase.team_id.is_(None)) & (KnowledgeBase.user_id == user.id)
    if roles:
        cond = or_(cond, KnowledgeBase.team_id.in_(list(roles)))
    rows = (await db.execute(select(KnowledgeBase).where(cond).order_by(KnowledgeBase.created_at))).scalars().all()
    return [(r, (r.user_id == user.id) if r.team_id is None else roles.get(r.team_id) in MANAGERS) for r in rows]


async def get_manageable(db: AsyncSession, user: User, kb_id: Any) -> KnowledgeBase:
    try:
        wanted = uuid.UUID(str(kb_id))
    except ValueError as exc:
        raise LookupError("No such knowledge base.") from exc
    for row, can_manage in await visible(db, user):
        if row.id == wanted:
            if not can_manage:
                raise PermissionError("Only a team owner or admin can change this knowledge base.")
            return row
    raise LookupError("No such knowledge base.")


async def get_visible(db: AsyncSession, user: User, kb_id: Any) -> KnowledgeBase:
    try:
        wanted = uuid.UUID(str(kb_id))
    except ValueError as exc:
        raise LookupError("No such knowledge base.") from exc
    for row, _ in await visible(db, user):
        if row.id == wanted:
            return row
    raise LookupError("No such knowledge base.")


async def save(db: AsyncSession, user: User, body: dict, row: KnowledgeBase | None = None) -> KnowledgeBase:
    body = body or {}
    creating = row is None
    if creating:
        team_id = None
        if body.get("team_id"):
            try:
                team_id = uuid.UUID(str(body["team_id"]))
            except ValueError as exc:
                raise KnowledgeError("Pick one of your teams.") from exc
            if (await _roles(db, user)).get(team_id) not in MANAGERS:
                raise KnowledgeError("Only a team owner or admin can link a knowledge base for the team.")
        owner = KnowledgeBase.team_id == team_id if team_id else (KnowledgeBase.team_id.is_(None)) & (KnowledgeBase.user_id == user.id)
        count = len((await db.execute(select(KnowledgeBase.id).where(owner))).all())
        if count >= MAX_PER_OWNER:
            raise KnowledgeError(f"At most {MAX_PER_OWNER} knowledge bases each.")
        row = KnowledgeBase(user_id=user.id, team_id=team_id)
    if creating or "name" in body:
        name = _text(body.get("name"), 80)
        if not name:
            raise KnowledgeError("Give it a name, e.g. Company handbook.")
        row.name = name
    if creating or "base_url" in body:
        row.base_url = clean_base_url(body.get("base_url", ""))
    if creating or "project_id" in body:
        row.project_id = clean_project(body.get("project_id", ""))
    if "description" in body:
        row.description = _text(body.get("description"), 300)
    if "enabled" in body:
        row.enabled = bool(body.get("enabled"))
    key = str(body.get("api_key") or "").strip()
    used = (row.base_url, row.key_enc)
    if key:
        if len(key) > 500 or any(c.isspace() for c in key):
            raise KnowledgeError("That doesn't look like a Memoryx key (they start with lwk_).")
        row.key_enc = encrypt(key)
    elif creating:
        raise KnowledgeError("Paste a Memoryx service key with Read knowledge (and Read memory) access.")
    if row.team_id is not None and (key or "base_url" in body) and await key_kind(row) == PERSONAL:
        await db.rollback()
        raise KnowledgeError(PERSONAL_TEAM_KEY)
    if creating:
        db.add(row)
    await db.commit()
    await db.refresh(row)
    _CACHE.clear()
    if key and used[1] and decrypt(used[1]) != key:
        from app.org_knowledge import sign_in

        await sign_in.release(db, *used)
    return row


_KEYS: dict[tuple[str, str], str] = {}  # (address, encrypted key) -> its kind; a key's kind never changes


async def key_kind(row: KnowledgeBase, *, transport=None) -> str:
    """"service" (acts for the users Lumio names, each kept apart), "personal" (always acts as the person who made it,
    whatever user is named) or "" when Memoryx couldn't say."""
    if not row.key_enc:
        return ""
    known = _KEYS.get((row.base_url, row.key_enc))
    if known:
        return known
    try:
        data = await call(row, "GET", ME_PATH, transport=transport, prefix="")
    except KnowledgeError as exc:
        log.info("memoryx key type unknown: %s", exc)
        return ""
    key = data.get("key") if isinstance(data.get("key"), dict) else {}
    kind = str(key.get("kind") or "")
    if kind not in (SERVICE, PERSONAL):
        return ""
    if len(_KEYS) > 500:
        _KEYS.clear()
    _KEYS[(row.base_url, row.key_enc)] = kind
    return kind


async def acts_as(row: KnowledgeBase, user: User, *, transport=None) -> dict | None:
    """How to name this user to Memoryx when reading or changing their memory, or None when it must not be touched.

    A service key names the Lumio user. A personal key on the user's own link is their own Memoryx account, so no one is
    named. A personal key on a team link would reach its owner's memories for every member, so it is never used; nor is
    a key whose kind Memoryx couldn't confirm."""
    kind = await key_kind(row, transport=transport)
    if kind == SERVICE:
        return {"userId": str(user.id)}
    if kind == PERSONAL and row.team_id is None and row.user_id == user.id:
        return {}
    return None


async def call(row: KnowledgeBase, method: str, path: str, body: dict | None = None, *, transport=None, prefix: str = AGENT_PATH) -> dict:
    """One request to the Memoryx agent API. Raises KnowledgeError with a plain reason."""
    import httpx

    from app.connectors.urlsafety import UnsafeUrl, validate_public_url

    url = f"{row.base_url}{prefix}{path}"
    if transport is None:
        try:
            await validate_public_url(url)
        except UnsafeUrl as exc:
            raise KnowledgeError(str(exc)) from exc
    headers = {"Accept": "application/json", "User-Agent": "Lumio/1.0"}
    key = decrypt(row.key_enc) if row.key_enc else ""
    if key:
        headers["Authorization"] = f"Bearer {key}"
    async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False, transport=transport) as client:
        try:
            resp = await client.request(method, url, headers=headers, json=body)
        except httpx.TimeoutException as exc:
            raise KnowledgeError("Memoryx didn't answer in time.") from exc
        except httpx.HTTPError as exc:
            raise KnowledgeError(f"Couldn't reach Memoryx ({type(exc).__name__}).") from exc
    if resp.status_code == 403 and method != "GET" and "/memories" in path:
        raise KnowledgeError(f"Memoryx refused to change memory with this key ({_reason(resp)}). Give the key Write memory access.")
    if resp.status_code in (401, 403):
        raise KnowledgeError("Memoryx refused the key. Check it hasn't expired and has Read knowledge access to this project.")
    if resp.status_code == 404:
        raise KnowledgeError("Memoryx has no such project for this key. Check the project id.")
    if resp.status_code == 429:
        raise KnowledgeError("Memoryx is limiting requests for this key; try again shortly.")
    if resp.status_code >= 400:
        raise KnowledgeError(f"Memoryx answered HTTP {resp.status_code}.")
    if len(resp.content) > MAX_RESPONSE:
        raise KnowledgeError("Memoryx sent back more than expected.")
    try:
        data = resp.json()
    except ValueError as exc:
        raise KnowledgeError("Memoryx sent back something that isn't JSON. Is the address right?") from exc
    return data if isinstance(data, dict) else {}


def _reason(resp) -> str:
    try:
        data = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code}"
    reason = data.get("error") or data.get("message") if isinstance(data, dict) else ""
    return _text(reason, 160) or f"HTTP {resp.status_code}"


async def _mark(db: AsyncSession | None, row: KnowledgeBase, error: str) -> None:
    if db is None:
        return
    try:
        if error:
            row.last_error = error[:300]
        else:
            row.last_ok_at, row.last_error = _now(), ""
        await db.commit()
    except Exception:  # noqa: BLE001 - recording health must never break a search
        await db.rollback()


async def test(db: AsyncSession | None, row: KnowledgeBase, *, transport=None) -> dict:
    """Check the address, key and project: the project must be one the key can open."""
    try:
        data = await call(row, "GET", "/projects", transport=transport)
    except KnowledgeError as exc:
        await _mark(db, row, str(exc))
        return {"ok": False, "error": str(exc)}
    projects = [p for p in data.get("projects") or [] if isinstance(p, dict)]
    match = next((p for p in projects if str(p.get("id")) == row.project_id), None)
    if match is None:
        error = "The key works, but it can't open that project. Check the project id, or the key's project limits."
        await _mark(db, row, error)
        return {"ok": False, "error": error, "projects": [_text(p.get("name"), 80) for p in projects][:20]}
    if row.team_id is not None and await key_kind(row, transport=transport) == PERSONAL:
        await _mark(db, row, PERSONAL_TEAM_KEY)
        return {"ok": False, "error": PERSONAL_TEAM_KEY}
    await _mark(db, row, "")
    return {"ok": True, "project": _text(match.get("name"), 120)}


def _passages(data: dict, limit: int) -> list[dict]:
    out = []
    for item in (data.get("results") or [])[:limit]:
        if isinstance(item, dict):
            out.append({"title": _text(item.get("title"), 160), "path": _text(item.get("path"), 300),
                        "snippet": _text(item.get("snippet"), 900)})  # fmt: skip
    return out


def _wiki(data: dict, limit: int) -> list[dict]:
    out = []
    for item in (data.get("results") or [])[:limit]:
        if isinstance(item, dict):
            out.append({"title": _text(item.get("title"), 160), "path": _text(item.get("path"), 300),
                        "summary": _text(item.get("content") or item.get("snippet"), 700)})  # fmt: skip
    return out


def _facts(data: dict, limit: int) -> list[dict]:
    out = []
    for item in (data.get("facts") or [])[:limit]:
        if not isinstance(item, dict):
            continue
        cites = []
        for ref in (item.get("evidence") or [])[:2]:
            if isinstance(ref, dict) and ref.get("sourcePath"):
                page = ref.get("page")
                cites.append(f"{_text(ref.get('sourcePath'), 200)}{f' p. {page}' if isinstance(page, int) else ''}")
        statement = item.get("statement") or " ".join(str(item.get(k) or "") for k in ("subject", "predicate", "object"))
        if _text(statement, 400):
            out.append({"fact": _text(statement, 400), "date": _text(item.get("date"), 40), "sources": cites})
    return out


_CACHE: dict[tuple, tuple[float, dict]] = {}
CACHE_S = 60


async def search(db: AsyncSession | None, row: KnowledgeBase, query: str, *, limit: int = 5, transport=None) -> dict:
    """Source passages, wiki pages and graph facts for one question, in parallel. A part that fails is left out and
    named in `errors`; only when every part fails is the whole search an error."""
    q = _text(query, 500)
    if not q:
        raise KnowledgeError("Say what to look for.")
    key = (str(row.id), row.updated_at.isoformat() if row.updated_at else "", q.lower(), limit)
    hit = _CACHE.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_S:
        return hit[1]
    if row.team_id is not None and await key_kind(row, transport=transport) == PERSONAL:
        # Linked before this was checked: its searches also see what is private to the key's owner.
        await _mark(db, row, PERSONAL_TEAM_KEY)
        raise KnowledgeError(PERSONAL_TEAM_KEY)
    p = f"/projects/{row.project_id}"
    from app.org_knowledge import shared

    *parts, told = await asyncio.gather(
        call(row, "POST", f"{p}/sources/search", {"query": q, "topK": limit, "maxChars": 900}, transport=transport),
        call(row, "POST", f"{p}/search", {"query": q, "topK": min(limit, 3), "includeContent": False}, transport=transport),
        call(row, "POST", f"{p}/kg/search", {"query": q, "maxFacts": limit}, transport=transport),
        shared.search(row, q, limit, transport=transport),
        return_exceptions=True,
    )
    names = ("passages", "wiki", "facts")
    shapers = (_passages, _wiki, _facts)
    out: dict[str, Any] = {"source": row.name, "passages": [], "wiki": [], "facts": [], "team_notes": [], "company_facts": [], "errors": []}
    for name, shaper, part in zip(names, shapers, parts):
        if isinstance(part, BaseException):
            out["errors"].append(f"{name}: {part}" if isinstance(part, KnowledgeError) else f"{name}: {type(part).__name__}")
        else:
            out[name] = shaper(part, limit)
    notes = told if isinstance(told, dict) else {}
    if len(out["errors"]) == len(parts) and not (notes.get("team_notes") or notes.get("company_facts")):
        first = parts[0]
        message = str(first) if isinstance(first, KnowledgeError) else "Memoryx couldn't be searched."
        await _mark(db, row, message)
        raise KnowledgeError(message)
    if notes:
        out.update(team_notes=notes["team_notes"], company_facts=notes["company_facts"], errors=out["errors"] + notes["errors"])
    await _mark(db, row, "")
    if len(_CACHE) > 500:
        _CACHE.clear()
    _CACHE[key] = (time.monotonic(), out)
    return out


async def for_user(db: AsyncSession, user: User) -> dict[str, KnowledgeBase]:
    """Enabled knowledge bases this user's agents may search, by a short unique name."""
    found: dict[str, KnowledgeBase] = {}
    for row, _ in await visible(db, user):
        if not row.enabled or not row.key_enc:
            continue
        base, n = slug(row.name), 2
        name = base
        while name in found:
            name, n = f"{base}-{n}", n + 1
        found[name] = row
    return found


def empty(result: dict) -> bool:
    return not any(result.get(k) for k in ("passages", "wiki", "facts", "team_notes", "company_facts"))
