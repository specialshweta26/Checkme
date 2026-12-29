"""What the What I know page does beyond editing one fact: its sections, moving a note between levels, how the user likes
answers, one readable file of everything, and a reset (docs/MEMORY.md "Seeing, editing, deleting, exporting").

Everything here works on one user's rows; the callers in memory_engine/routes.py pass the signed-in user."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import String, cast, delete, exists, func, select, update

from app.memory_engine.consolidate import record
from app.models import (
    ChatSession,
    Meeting,
    MemoryBlock,
    MemoryChange,
    MemoryEntity,
    MemoryEntityAlias,
    MemoryEpisode,
    MemoryExtractJob,
    MemoryPassage,
    MemoryRelation,
    MemorySync,
    SemanticDocument,
    User,
    WorkspaceAgent,
)

log = logging.getLogger(__name__)

USER_SCOPES = ("user", "user_shared")
SECTIONS = ("about", "meetings", "agent")
STYLE_CHARS = 1500
# The notes on how to write and answer: label -> (title, what it is for).
STYLE = {
    "prefs": ("How I like answers", "Used in every chat, by all your agents."),
    "voice": ("How I write", "Used when an agent drafts something in your name."),
    "voice_colleagues": ("How I write to colleagues", "Learned from your sent mail and refreshed about once a week, so an edit here can be replaced."),
    "voice_external": ("How I write to people outside", "Learned from your sent mail and refreshed about once a week, so an edit here can be replaced."),
}


class KnowError(ValueError):
    """Something the user asked for that can't be done, in words for them."""


def is_meeting():
    """Whether a memory is a meeting's notes: the meeting keeps the id of the memory it was saved as."""
    return exists().where(Meeting.user_id == MemoryPassage.user_id, Meeting.notes["memory_id"].astext == cast(MemoryPassage.id, String))


def in_section(section: str) -> list:
    if section == "agent":
        return [MemoryPassage.scope.not_in(USER_SCOPES)]
    shared = [MemoryPassage.scope.in_(USER_SCOPES)]
    if section == "meetings":
        return [*shared, is_meeting()]
    return [*shared, ~is_meeting()] if section == "about" else shared


async def agent_names(db, user) -> dict:
    rows = (await db.execute(select(WorkspaceAgent.id, WorkspaceAgent.name).where(WorkspaceAgent.user_id == user.id)
                             .order_by(WorkspaceAgent.pinned.desc(), WorkspaceAgent.archived.asc(), WorkspaceAgent.created_at))).all()  # fmt: skip
    return {agent_id: name for agent_id, name in rows}


async def origins(db, user, rows: list, names: dict) -> dict[int, dict]:
    """{memory id: the chat it came from}. Nothing for a memory that has no chat, or whose chat was deleted."""
    ids = {r.source_session_id for r in rows if r.source_session_id}
    if not ids:
        return {}
    chats = {c.id: c for c in (await db.execute(select(ChatSession).where(ChatSession.user_id == user.id, ChatSession.id.in_(ids)))).scalars()}
    out = {}
    for r in rows:
        chat = chats.get(r.source_session_id)
        if chat is None:
            continue
        if chat.group_id:
            out[r.id] = {"group_id": str(chat.group_id), "name": "a group chat"}
        elif chat.agent_id in names:
            out[r.id] = {"agent_id": str(chat.agent_id), "name": names[chat.agent_id]}
    return out


async def follow(db, user, old_id: int, new_id: int) -> None:
    """A meeting whose saved notes were corrected points at the corrected memory, so new notes replace that one."""
    for m in (await db.execute(select(Meeting).where(Meeting.user_id == user.id, Meeting.notes["memory_id"].astext == str(old_id)))).scalars():
        m.notes = {**(m.notes or {}), "memory_id": str(new_id)}


async def move(db, user, row, agent) -> MemoryPassage:
    """Give a memory to one agent only (``agent``), or to all of them (None). It is saved again at the other level, so a
    note made private leaves the shared copy in Memoryx too."""
    from app.agent.memory import remember
    from app.memory_engine.consolidate import rewrite_cards

    shared = row.scope in USER_SCOPES
    if agent is None and shared or agent is not None and not shared and row.agent_id == agent.id:
        return row
    if shared and await db.scalar(select(is_meeting()).where(MemoryPassage.id == row.id)):
        raise KnowError("Meeting notes stay shared, because meetings use them too.")
    old_id, text, subject = row.id, row.text or "", row.subject_entity_id
    before = await db.scalar(select(func.max(MemoryChange.id)).where(MemoryChange.user_id == user.id)) or 0
    new = await remember(
        db, user.id, row.kind or "archival", text, agent.id if agent is not None else row.agent_id,
        scope="agent" if agent is not None else "user", source_session_id=row.source_session_id,
        source_message_id=row.source_message_id, subject_entity_id=subject, predicate=row.predicate or "", trust=row.trust,
        # Always in that agent's prompt, and what the user calls private is looked for in chats (standing.private_notes).
        confidence=row.confidence, pinned=bool(row.pinned) or agent is not None,
    )  # fmt: skip
    if new is None:
        raise KnowError("That could not be moved.")
    old = await db.get(MemoryPassage, old_id)
    # "deleted", not removed: a copy on its way to Memoryx is found there by its words.
    old.status, old.valid_to = "deleted", datetime.now(timezone.utc)
    if agent is None:
        old.pinned = False  # no longer private, so chats that mention it needn't be kept from the other agents
    # The log says it was moved, not that something was learned, and older entries follow the memory.
    await db.execute(delete(MemoryChange).where(MemoryChange.user_id == user.id, MemoryChange.id > before, MemoryChange.op == "add",
                                                MemoryChange.target == f"fact:{new.id}"))  # fmt: skip
    await db.execute(update(MemoryChange).where(MemoryChange.user_id == user.id, MemoryChange.target == f"fact:{old_id}")
                     .values(target=f"fact:{new.id}"))  # fmt: skip
    where = f"only for {agent.name}" if agent is not None else "for all your agents"
    await record(db, user.id, "move", f"fact:{new.id}", "", text, f"you made it {where}")
    if subject is not None:  # every agent reads a person's card
        await db.execute(update(MemoryEntity).where(MemoryEntity.user_id == user.id, MemoryEntity.id == subject).values(summary="", card_built_at=None))
    await db.commit()
    if subject is not None:
        try:
            await rewrite_cards(db, user.id, only={subject})
            await db.commit()
        except Exception:  # noqa: BLE001 - the nightly pass writes it
            await db.rollback()
    return new


async def style(db, user) -> list[dict]:
    from app.agent.memory import read_core

    return [{"label": label, "title": title, "hint": hint, "text": await read_core(db, user, label)} for label, (title, hint) in STYLE.items()]


async def set_style(db, user, label: str, text: str) -> None:
    from app.agent.integrity import blocked
    from app.agent.memory import _SECRET_LANGUAGE, read_core, upsert_core
    from app.agents.service import ensure_default_agent

    if label not in STYLE:
        raise KnowError("Unknown note.")
    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    if _SECRET_LANGUAGE.search(text):
        raise KnowError("Passwords, keys and codes can't be kept in memory.")
    if blocked(text):
        raise KnowError("A rule that changes, hides or invents figures can't be saved.")
    before = await read_core(db, user, label)
    if text == before:
        return
    await upsert_core(db, user.id, label, text, (await ensure_default_agent(db, user)).id)
    await record(db, user.id, "voice", f"block:{label}", before, text, "you changed it")
    await db.commit()


def _day(when) -> str:
    return when.strftime("%d %b %Y") if when else ""


async def document(db, user) -> str:
    """Everything Lumio remembers for this user, as one file a person can read."""
    names = await agent_names(db, user)
    people = {e.id: e for e in (await db.execute(select(MemoryEntity).where(MemoryEntity.user_id == user.id))).scalars()}

    async def facts(section: str) -> list:
        return (await db.execute(select(MemoryPassage).where(MemoryPassage.user_id == user.id, MemoryPassage.status == "active",
                                                             *in_section(section)).order_by(MemoryPassage.id))).scalars().all()  # fmt: skip

    def line(row) -> str:
        about = people.get(row.subject_entity_id)
        return f"- {' '.join((row.text or '').split())}" + (f" (about {about.name})" if about is not None else "") + f" [{_day(row.valid_from or row.created_at)}]"

    out = ["# What Lumio remembers about me", "", f"Downloaded on {_day(datetime.now(timezone.utc))}."]

    def add(title: str, lines: list[str]) -> None:
        out.extend(["", f"## {title}", "", *(lines or ["Nothing yet."])])

    add("About me", [line(r) for r in await facts("about")])
    notes = []
    for item in await style(db, user):
        if item["text"].strip():
            notes += [f"### {item['title']}", "", item["text"].strip(), ""]
    add("How I like answers and how I write", notes)
    emails: dict[int, list[str]] = {}
    for eid, value in (await db.execute(select(MemoryEntityAlias.entity_id, MemoryEntityAlias.value).where(
            MemoryEntityAlias.user_id == user.id, MemoryEntityAlias.kind == "email"))).all():  # fmt: skip
        emails.setdefault(eid, []).append(value)
    listed = []
    for e in sorted(people.values(), key=lambda e: (-(e.salience or 0), e.id)):
        if e.kind == "person" and e.status == "active":
            listed.append(f"- **{e.name}**" + (f" ({', '.join(sorted(emails[e.id]))})" if e.id in emails else "")
                          + (f": {e.summary}" if e.summary else "")
                          + f" Emails sent {e.mail_out or 0}, received {e.mail_in or 0}; meetings {e.meetings or 0}.")  # fmt: skip
    add("People", listed)
    add("Meetings", [line(r) for r in await facts("meetings")])
    own: dict = {}
    for r in await facts("agent"):
        own.setdefault(names.get(r.agent_id, "An agent"), []).append(line(r))
    add("Only for one agent", [part for name, lines in own.items() for part in (f"### {name}", "", *lines, "")])
    past = (await db.execute(select(MemoryEpisode).where(MemoryEpisode.user_id == user.id, MemoryEpisode.status == "active")
                             .order_by(MemoryEpisode.id))).scalars().all()  # fmt: skip
    from app.memory_engine.memoryx import episode_text

    add("Past work", [f"- {episode_text(e)} [{_day(e.created_at)}]" for e in past])
    docs = (await db.execute(select(SemanticDocument.title, SemanticDocument.created_at).where(
        SemanticDocument.user_id == user.id, SemanticDocument.status == "active", SemanticDocument.source != "fact")
        .order_by(SemanticDocument.id))).all()  # fmt: skip
    add("Files it can search", [f"- {title or 'Untitled'} [{_day(at)}]" for title, at in docs])
    return "\n".join(out).rstrip() + "\n"


async def reset(db, user) -> dict:
    """Delete everything Lumio remembers for this user, and queue removing the copies in Memoryx. Chats, goals, tasks,
    skills, meetings and settings stay. What was read from mail and calendar stays marked as read, so the same people
    don't come straight back."""
    from app.memory_engine import memoryx

    uid = user.id
    # A copy that may be on its way to Memoryx is found there by its words, so its memory is kept, marked deleted.
    unsure = {
        kind: set((await db.execute(select(MemorySync.source_id).where(
            MemorySync.user_id == uid, MemorySync.kind == kind, MemorySync.remote_id.is_(None), MemorySync.attempts > 0))).scalars())
        for kind in (memoryx.FACT, memoryx.EPISODE)
    }  # fmt: skip
    queued = await memoryx.drop_chats(db, user)
    removed = {}
    for model, keep in ((MemoryExtractJob, ()), (MemoryChange, ()), (MemoryRelation, ()), (MemoryEntityAlias, ()),
                        (MemoryPassage, unsure[memoryx.FACT]), (MemoryEntity, ()), (MemoryEpisode, unsure[memoryx.EPISODE]),
                        (MemoryBlock, ()), (SemanticDocument, ())):  # fmt: skip
        if keep:
            await db.execute(update(model).where(model.user_id == uid, model.id.in_(keep)).values(status="deleted"))
        gone = await db.execute(delete(model).where(model.user_id == uid, model.id.not_in(keep) if keep else True)
                                .execution_options(synchronize_session=False))  # fmt: skip
        removed[model.__tablename__] = gone.rowcount or 0
    await db.execute(update(User).where(User.id == uid).values(memory_reset_at=func.now()))
    await db.commit()
    log.warning("memory reset for one user: %s, %s chats to take out of memoryx", removed, queued)
    return {"facts": removed["memory_passages"], "people": removed["memory_entities"]}
