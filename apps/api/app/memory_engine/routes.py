"""What I know: the user's view of their own memory — people, facts, and what changed — with edit, undo and forget.

Every route reads and writes only the signed-in user's rows (user_id filters on every query); an id that belongs to
another user answers 404, the same as one that doesn't exist.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.memory_engine import entities as ent
from app.memory_engine import know
from app.memory_engine.consolidate import effective_confidence, record
from app.memory_engine.standing import scrub_old_notes
from app.models import MemoryChange, MemoryEntity, MemoryEntityAlias, MemoryPassage, MemoryRelation, SemanticDocument, User, WorkspaceAgent

log = logging.getLogger(__name__)
router = APIRouter(prefix="/memory", tags=["memory"])

USER_SCOPES = know.USER_SCOPES
UNDOABLE = {"add", "supersede", "fade", "card", "voice", "self"}
# Card rewrites and tidy-ups are the assistant's own housekeeping: kept in the log, not shown as learning.
HIDDEN_OPS = {"card", "tidy"}
UNDO_LABELS = {"add": "Remove", "supersede": "Restore the old one", "fade": "Keep it", "voice": "Undo", "self": "Undo"}
SOURCES = {"user_said": "You told me", "inferred": "Worked out from your chats and mail", "third_party": "From someone else's email"}
OP_LABELS = {
    "add": "Learned", "supersede": "Updated", "fade": "Faded", "merge": "Merged", "card": "Card rewritten",
    "self": "Marked as you", "forget": "Forgotten", "voice": "Writing style updated",
    "move": "Moved",
}


def _iso(when: datetime | None) -> str:
    return when.isoformat() if when else ""


def _fact(row: MemoryPassage) -> dict:
    return {
        "id": row.id, "text": row.text, "status": row.status, "trust": row.trust, "predicate": row.predicate,
        "source": SOURCES.get(row.trust, "Worked out from your chats and mail"),
        "unsure": row.trust != "user_said" and effective_confidence(row) < 0.45,
        "confidence": effective_confidence(row), "reinforced": row.reinforced,
        "valid_from": _iso(row.valid_from or row.created_at), "valid_to": _iso(row.valid_to),
        "subject_id": row.subject_entity_id, "pinned": bool(row.pinned),
    }


async def _emails(db: AsyncSession, user_id, ids: list[int]) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    if ids:
        for eid, value in (await db.execute(select(MemoryEntityAlias.entity_id, MemoryEntityAlias.value).where(
                MemoryEntityAlias.user_id == user_id, MemoryEntityAlias.kind == "email",
                MemoryEntityAlias.entity_id.in_(ids)))).all():
            out.setdefault(eid, []).append(value)
    return out


def _person(e: MemoryEntity, orgs: dict[int, str], emails: dict[int, list[str]], facts: dict[int, int]) -> dict:
    return {
        "id": e.id, "name": e.name, "org": orgs.get(e.org_id, ""), "emails": sorted(emails.get(e.id, [])),
        "card": e.summary or "", "mail_in": e.mail_in or 0, "mail_out": e.mail_out or 0, "meetings": e.meetings or 0,
        "last_contact": _iso(e.last_interaction_at), "salience": e.salience, "facts": facts.get(e.id, 0),
        "is_me": e.status == "self",
    }


async def _owned(db: AsyncSession, model, user: User, row_id: int):
    row = await db.get(model, row_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "Not found")
    return row


@router.get("/people")
async def people(q: str = "", user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """The user's people, most important first, and the addresses memory treats as the user's own."""
    cond = [MemoryEntity.user_id == user.id, MemoryEntity.kind == "person", MemoryEntity.status.in_(("active", "self"))]
    if q.strip():
        cond.append(func.lower(MemoryEntity.name).contains(q.strip().lower()[:80]))
    rows = (await db.execute(select(MemoryEntity).where(*cond).order_by(MemoryEntity.salience.desc(), MemoryEntity.id).limit(100))).scalars().all()
    ids = [e.id for e in rows]
    orgs = await ent.names_for(db, user.id, {e.org_id for e in rows if e.org_id})
    emails = await _emails(db, user.id, ids)
    counts = dict((await db.execute(select(MemoryPassage.subject_entity_id, func.count()).where(
        MemoryPassage.user_id == user.id, MemoryPassage.status == "active", MemoryPassage.subject_entity_id.in_(ids or [-1]))
        .group_by(MemoryPassage.subject_entity_id))).all())
    listed = [_person(e, orgs, emails, counts) for e in rows
              if " ".join((e.name or "").lower().split()) != " ".join((user.display_name or "").lower().split()) or e.status == "self"]
    return {"people": [p for p in listed if not p["is_me"]], "me": [p for p in listed if p["is_me"]]}


@router.get("/people/{entity_id}")
async def person(entity_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    e = await _owned(db, MemoryEntity, user, entity_id)
    if e.kind != "person" or e.status not in ("active", "self"):
        raise HTTPException(404, "Not found")
    facts = (await db.execute(select(MemoryPassage).where(
        MemoryPassage.user_id == user.id, MemoryPassage.subject_entity_id == e.id,
        MemoryPassage.status.in_(("active", "superseded", "faded"))).order_by(MemoryPassage.id.desc()).limit(60))).scalars().all()
    partners = (await db.execute(
        select(MemoryEntity.name, MemoryRelation.count)
        .join(MemoryRelation, (MemoryRelation.b_id == MemoryEntity.id) | (MemoryRelation.a_id == MemoryEntity.id))
        .where(MemoryRelation.user_id == user.id, (MemoryRelation.a_id == e.id) | (MemoryRelation.b_id == e.id),
               MemoryEntity.id != e.id, MemoryEntity.status == "active")
        .order_by(MemoryRelation.count.desc()).limit(8))).all()
    orgs = await ent.names_for(db, user.id, {e.org_id} if e.org_id else set())
    return {
        **_person(e, orgs, await _emails(db, user.id, [e.id]), {e.id: sum(1 for f in facts if f.status == "active")}),
        "current": [_fact(f) for f in facts if f.status == "active"],
        "history": [_fact(f) for f in facts if f.status != "active"],
        "meets_with": [{"name": n, "count": c} for n, c in partners],
    }


class NoteIn(BaseModel):
    text: str = Field(min_length=2, max_length=1000)


@router.post("/people/{entity_id}/notes")
async def add_note(entity_id: int, body: NoteIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Add something the user knows about this person. Saved as said by the user; their card is rewritten now."""
    from app.agent.memory import remember
    from app.memory_engine.consolidate import rewrite_cards

    e = await _owned(db, MemoryEntity, user, entity_id)
    if e.kind != "person" or e.status != "active":
        raise HTTPException(404, "Not found")
    text = " ".join(body.text.split())
    if e.name.split()[0].lower() not in text.lower():
        text = f"{e.name}: {text}"  # a note read later on its own still says who it is about
    row = await remember(db, user.id, "archival", text, subject_entity_id=e.id, trust="user_said")
    if row is None:
        raise HTTPException(400, "Could not save")
    try:
        await rewrite_cards(db, user.id, only={e.id})
        await db.commit()
    except Exception:  # noqa: BLE001 - the note is saved; the card catches up on the next pass
        await db.rollback()
    return await person(entity_id, user, db)


@router.post("/facts")
async def add_fact(body: NoteIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Tell memory something directly. Saved as said by the user, for all of their agents."""
    from app.agent.memory import remember

    row = await remember(db, user.id, "archival", " ".join(body.text.split()), trust="user_said")
    if row is None:
        raise HTTPException(400, "Could not save")
    return {"ok": True, "fact": _fact(row)}


class SelfIn(BaseModel):
    is_me: bool = True


@router.post("/people/{entity_id}/me")
async def mark_me(entity_id: int, body: SelfIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    e = await _owned(db, MemoryEntity, user, entity_id)
    emails = (await _emails(db, user.id, [e.id])).get(e.id) or []
    row = await ent.set_self(db, user.id, emails[0] if emails else e.name, body.is_me, by_user=True)
    if row is None:
        raise HTTPException(404, "Not found")
    await db.commit()
    change = (await db.execute(select(MemoryChange.id).where(MemoryChange.user_id == user.id, MemoryChange.op == "self",
                                                             MemoryChange.target == f"entity:{e.id}")
                               .order_by(MemoryChange.id.desc()).limit(1))).scalar()
    return {"ok": True, "is_me": body.is_me, "change_id": change}  # lets the page offer Undo straight away


@router.delete("/people/{entity_id}")
async def forget_person(entity_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Forget a person everywhere: their record, addresses, every fact about them, cards and logged copies."""
    from app.agent.memory import _forget_everywhere
    from app.agents.service import ensure_default_agent

    e = await _owned(db, MemoryEntity, user, entity_id)
    emails = (await _emails(db, user.id, [e.id])).get(e.id) or []
    owner = await ensure_default_agent(db, user)
    removed = await _forget_everywhere(db, user, owner, e.name)
    for email in emails:
        removed += await _forget_everywhere(db, user, owner, email)
    e.status = "deleted"
    await record(db, user.id, "forget", f"entity:{e.id}", "", "", "you asked to forget a person")
    name = e.name
    await db.commit()
    for needle in (name, *emails):
        await _forget_extracted(db, user, needle)
    return {"ok": True, "removed": len(set(removed))}


async def _forget_extracted(db, user, text: str) -> None:
    """Copies Lumio sent to Memoryx are deleted by id (memory_engine/memoryx.py). This takes out the chats
    that say it, and what Memoryx extracted by itself. Best effort."""
    try:
        from app.memory_engine import memoryx
        from app.org_knowledge import agent_memory

        await memoryx.forget_chats(db, user, text)
        await db.commit()
        await agent_memory.forget(db, user, None, text)
    except Exception:  # noqa: BLE001 - it is already gone from Lumio
        log.info("memoryx forget skipped", exc_info=True)


@router.get("/sync")
async def sync_status(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """The long-term copy in Memoryx: whether it is used, how many memories are there, how many wait, and why."""
    from app.memory_engine import memoryx

    return await memoryx.status(db, user)


@router.get("/drawn")
async def drawn(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """What Memoryx worked out from the user's chats by itself, apart from the copies Lumio sent."""
    from app.memory_engine import memoryx

    return await memoryx.drawn(db, user)


@router.get("/documents")
async def documents(q: str = "", user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """The files whose text the user's agents can search, newest first."""
    mine = [SemanticDocument.user_id == user.id, SemanticDocument.status == "active", SemanticDocument.source != "fact"]
    words = q.strip()[:80]
    match = [SemanticDocument.title.icontains(words, autoescape=True) | SemanticDocument.body.icontains(words, autoescape=True)] if words else []
    rows = (await db.execute(select(SemanticDocument.id, SemanticDocument.title, func.left(SemanticDocument.body, 200), SemanticDocument.created_at)
                             .where(*mine, *match).order_by(SemanticDocument.id.desc()).limit(200))).all()  # fmt: skip
    return {"total": await db.scalar(select(func.count()).select_from(SemanticDocument).where(*mine)),
            "documents": [{"id": i, "title": title, "start": " ".join(start.split()), "at": _iso(at)} for i, title, start, at in rows]}  # fmt: skip


@router.delete("/documents/{document_id}")
async def delete_document(document_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Agents can't search this file any more. The file stays in the chat it was attached to."""
    await db.delete(await _owned(db, SemanticDocument, user, document_id))
    await db.commit()
    return {"ok": True}


@router.get("/facts")
async def facts(q: str = "", user: User = Depends(current_user), db: AsyncSession = Depends(get_db),
                section: Literal["", "about", "meetings", "agent"] = ""):  # fmt: skip
    """What memory holds, newest first: all that the user's agents share, or one section of the page. "agent" is what
    only one agent reads."""
    base = [MemoryPassage.user_id == user.id, MemoryPassage.status == "active", *know.in_section(section)]
    cond = [*base, func.lower(MemoryPassage.text).contains(q.strip().lower()[:80], autoescape=True)] if q.strip() else base
    rows = (await db.execute(select(MemoryPassage).where(*cond).order_by(MemoryPassage.id.desc()).limit(200))).scalars().all()
    total = await db.scalar(select(func.count()).select_from(MemoryPassage).where(*base))
    names = await ent.names_for(db, user.id, {r.subject_entity_id for r in rows if r.subject_entity_id})
    agents = await know.agent_names(db, user)
    came = await know.origins(db, user, rows, agents)
    return {
        "total": total,
        "facts": [{
            **_fact(r), "about": names.get(r.subject_entity_id, ""), "chat": came.get(r.id),
            "agent": None if r.scope in USER_SCOPES else {"id": str(r.agent_id), "name": agents.get(r.agent_id, "An agent")},
        } for r in rows],
        "agents": [{"id": str(i), "name": name} for i, name in agents.items()],
    }  # fmt: skip


class FactIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


async def _active(db: AsyncSession, user: User, fact_id: int) -> MemoryPassage:
    row = await _owned(db, MemoryPassage, user, fact_id)
    if row.status != "active":
        raise HTTPException(404, "Not found")
    return row


@router.patch("/facts/{fact_id}")
async def edit_fact(fact_id: int, body: FactIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Correct a fact: the corrected text replaces it (the old one is kept as history) and counts as said by the user."""
    from app.agent.memory import remember

    old = await _active(db, user, fact_id)
    own = old.scope not in USER_SCOPES
    row = await remember(db, user.id, old.kind or "archival", body.text.strip(), old.agent_id if own else None,
                         scope="agent" if own else "user", supersedes_id=old.id, source_session_id=old.source_session_id,
                         subject_entity_id=old.subject_entity_id, predicate=old.predicate, trust="user_said")  # fmt: skip
    if row is None:
        raise HTTPException(400, "Could not save")
    if row.id != fact_id:
        if old.status == "active":  # it now says the same as another one, which stays
            old.status, old.valid_to = "superseded", datetime.now(timezone.utc)
        await know.follow(db, user, fact_id, row.id)
        await db.commit()
    return {"ok": True, "fact": _fact(row)}


class LevelIn(BaseModel):
    agent_id: uuid.UUID | None = None  # None: all of the user's agents


@router.post("/facts/{fact_id}/level")
async def move_fact(fact_id: int, body: LevelIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Keep a memory for one agent only, or share it with all of them."""
    row = await _active(db, user, fact_id)
    agent = await _owned(db, WorkspaceAgent, user, body.agent_id) if body.agent_id else None
    text, hide = row.text or "", agent is not None and row.scope in USER_SCOPES
    try:
        moved = await know.move(db, user, row, agent)
    except know.KnowError as exc:
        raise HTTPException(409, str(exc)) from exc
    if hide:  # chats that say it were sent to Memoryx for every agent
        await _forget_extracted(db, user, text)
    return {"ok": True, "id": moved.id}


@router.get("/style")
async def get_style(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """How the user likes answers and how they write: the notes every agent follows."""
    return {"notes": await know.style(db, user)}


class StyleIn(BaseModel):
    text: str = Field(default="", max_length=know.STYLE_CHARS)


@router.put("/style/{label}")
async def put_style(label: str, body: StyleIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        await know.set_style(db, user, label, body.text)
    except know.KnowError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"notes": await know.style(db, user)}


@router.get("/download")
async def download(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Everything Lumio remembers for this user, as one readable file."""
    return Response(await know.document(db, user), media_type="text/markdown; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="lumio-memory-{date.today().isoformat()}.md"', "Cache-Control": "no-store"})  # fmt: skip


class ResetIn(BaseModel):
    confirm: Literal["RESET"]  # typed by the user on the page


@router.post("/reset")
async def reset(body: ResetIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Delete everything Lumio remembers for this user. It can't be undone."""
    return {"ok": True, "removed": await know.reset(db, user)}


@router.delete("/facts/{fact_id}")
async def delete_fact(fact_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    row = await _owned(db, MemoryPassage, user, fact_id)
    if row.status == "deleted":
        return {"ok": True}
    row.status, row.valid_to = "deleted", datetime.now(timezone.utc)
    # Logged copies of a deleted fact's text go with it; the log keeps only that something was deleted.
    await db.execute(MemoryChange.__table__.delete().where(MemoryChange.user_id == user.id, MemoryChange.target == f"fact:{row.id}"))
    await record(db, user.id, "forget", f"fact:{row.id}", "", "", "you deleted a fact")
    await scrub_old_notes(db, user.id, row.text or "")
    await db.commit()
    await _forget_extracted(db, user, row.text or "")
    return {"ok": True}


@router.get("/suggestions")
async def suggestions(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """People worth a quick note: worked with a lot, quiet for three weeks or more."""
    from app.memory_engine.routines import reconnect

    return {"reconnect": await reconnect(db, user.id)}


@router.get("/changes")
async def changes(days: int = 7, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """What memory changed in the last `days` days (the weekly digest), newest first, with counts by kind."""
    since = datetime.now(timezone.utc) - timedelta(days=max(1, min(days, 90)))
    rows = (await db.execute(select(MemoryChange).where(MemoryChange.user_id == user.id, MemoryChange.created_at >= since,
                                                        MemoryChange.op.not_in(HIDDEN_OPS))
                             .order_by(MemoryChange.id.desc()).limit(300))).scalars().all()
    counts: dict[str, int] = {}
    for c in rows:
        if not c.undone_at:
            counts[c.op] = counts.get(c.op, 0) + 1
    return {
        "since": since.isoformat(),
        "counts": counts,
        "changes": [{
            "id": c.id, "op": c.op, "label": OP_LABELS.get(c.op, c.op), "target": c.target, "before": c.before,
            "after": c.after, "reason": c.reason, "at": _iso(c.created_at), "undone": bool(c.undone_at),
            "can_undo": c.op in UNDOABLE and not c.undone_at, "undo_label": UNDO_LABELS.get(c.op, "Undo"),
        } for c in rows],
    }


@router.post("/changes/{change_id}/undo")
async def undo(change_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    c = await _owned(db, MemoryChange, user, change_id)
    if c.undone_at or c.op not in UNDOABLE:
        raise HTTPException(409, "This change can't be undone.")
    kind, _, raw = c.target.partition(":")
    if kind == "entity" and c.op == "self" and raw.isdigit():
        # "This is me" / "not me", taken back: the opposite, recorded as the user's own word.
        e = await _owned(db, MemoryEntity, user, int(raw))
        emails = (await _emails(db, user.id, [e.id])).get(e.id) or []
        was_me = bool(c.after)  # the change marked it as the user's
        await ent.set_self(db, user.id, emails[0] if emails else e.name, not was_me, by_user=True)
        c.undone_at = datetime.now(timezone.utc)
        await db.commit()
        return {"ok": True}
    if kind == "block" and c.op == "voice" and raw in know.STYLE:
        from app.agent.memory import upsert_core
        from app.agents.service import ensure_default_agent

        chief = await ensure_default_agent(db, user)
        await upsert_core(db, user.id, raw, c.before or "", chief.id)
        c.undone_at = datetime.now(timezone.utc)
        await db.commit()
        return {"ok": True}
    if not raw.isdigit():
        raise HTTPException(409, "This change can't be undone.")
    now = datetime.now(timezone.utc)
    if kind == "fact":
        row = await _owned(db, MemoryPassage, user, int(raw))
        if c.op == "add":
            row.status, row.valid_to = "deleted", now
        elif c.op in ("supersede", "fade"):
            if c.op == "supersede":
                # Retire what replaced it: the active fact with the newer text.
                newer = (await db.execute(select(MemoryPassage).where(
                    MemoryPassage.user_id == user.id, MemoryPassage.status == "active",
                    func.lower(MemoryPassage.text) == (c.after or "").lower()))).scalars().first()
                if newer is not None:
                    newer.status, newer.valid_to = "superseded", now
            row.status, row.valid_to, row.last_confirmed_at = "active", None, now  # confirmed: it won't fade again soon
    elif kind == "entity" and c.op == "card":
        e = await _owned(db, MemoryEntity, user, int(raw))
        e.summary, e.card_built_at = c.before or "", now
    else:
        raise HTTPException(409, "This change can't be undone.")
    c.undone_at = now
    await db.commit()
    return {"ok": True}
