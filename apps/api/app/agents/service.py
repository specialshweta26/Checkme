from __future__ import annotations

import uuid
import re

from sqlalchemy import delete as sql_delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.collab import GROUP_MEMBER_MAX, GROUP_MEMBER_MIN
from app.agents.focus import FOCUSES, focus_label, normalize_focus, suggested_tasks

from app.models import (
    AgentConnector,
    AgentGroup,
    AgentGroupMember,
    AgentToolkit,
    AgentJob,
    AgentSkill,
    Automation,
    ChatMessage,
    ChatSession,
    Connector,
    MemoryBlock,
    MemoryPassage,
    ScheduledTask,
    User,
    WorkspaceAgent,
)

DEFAULT_AGENT_NAME = "Chief"
DEFAULT_AGENT_TITLE = "chief of staff"
DEFAULT_AGENT_COLOR = "#f97316"
AGENT_COLORS = ("#f97316", "#2f6bff", "#10b981", "#8b5cf6", "#ec4899", "#eab308")
NAME_MAX = 80
INSTRUCTIONS_MAX = 8000
OUTCOME_MAX = 400
AVATAR_MAX = 600_000


class AgentError(ValueError):
    pass


def _clean_focus(value) -> str:
    try:
        return normalize_focus(value)
    except ValueError as exc:
        raise AgentError(str(exc)) from exc


# Agents use the twelve Lumio mascots (apps/web/public/agents, apps/web/app/components/mascots.ts); the agent's
# color tints the mascot in the app.
MASCOTS = tuple(f"mascot:{i:02d}" for i in range(1, 13))


def mascot_for(index: int) -> str:
    return MASCOTS[index % len(MASCOTS)]


def _clean_mascot(value) -> str:
    raw = str(value or "").strip()
    if raw not in MASCOTS:
        raise AgentError("Choose one of the agent icons.")
    return raw


def _clean_avatar(value) -> str:
    raw = str(value or "").strip()
    if len(raw) > AVATAR_MAX:
        raise AgentError("Avatar image is too large. Choose an image under 400 KB.")
    if raw.startswith("data:image/"):
        if not re.fullmatch(r"data:image/(?:webp|png|jpeg);base64,[A-Za-z0-9+/]+={0,2}", raw):
            raise AgentError("Use a PNG, JPEG, or WebP avatar image.")
        return raw
    if len(raw) > 16:
        raise AgentError("Choose one of the available avatar icons or upload an image.")
    return raw


def pick_color(index: int) -> str:
    return AGENT_COLORS[index % len(AGENT_COLORS)]


def serialize_agent(row: WorkspaceAgent) -> dict:
    from app.agent_browsers.service import serialize as agent_browser
    from app.budgets.service import limits as agent_limits
    from app.handoffs.service import rule as handoff_rule

    return {
        "id": str(row.id),
        "name": row.name,
        "title": row.title or "",
        "instructions": row.instructions or "",
        "focus": getattr(row, "focus", "") or "",
        "focus_label": focus_label(getattr(row, "focus", "") or ""),
        "suggested_tasks": suggested_tasks(getattr(row, "focus", "") or ""),
        "color": row.color or DEFAULT_AGENT_COLOR,
        "avatar": getattr(row, "avatar", "") or "",
        "kind": row.kind or "custom",
        "pinned": bool(getattr(row, "pinned", False)),
        "archived": bool(getattr(row, "archived", False)),
        "unread": bool(getattr(row, "unread", False)),
        "lessons": [{"id": str(x.get("id")), "text": str(x.get("text") or "")} for x in (getattr(row, "lessons", None) or []) if isinstance(x, dict)],
        "accepts_from": handoff_rule(row),
        "limits": agent_limits(row),
        "browser": agent_browser(row),
    }


def serialize_group(row: AgentGroup, members: list[WorkspaceAgent]) -> dict:
    owner_id = str(row.owner_id) if getattr(row, "owner_id", None) else None
    return {
        "id": str(row.id),
        "name": row.name,
        "outcome": getattr(row, "outcome", "") or "",
        "owner_id": owner_id,
        "members": [serialize_agent(m) for m in members],
    }


MAIN = "main"  # ChatSession.channel of the Chat page


def session_belongs(sess, agent_id=None, group_id=None, channel="") -> bool:
    """True when this chat thread is listed in the selected window: the Chat page, an agent's or a group's."""
    if (getattr(sess, "channel", "") or "") != (channel or ""):
        return False
    if channel == MAIN:
        return not getattr(sess, "group_id", None)
    if group_id:
        return str(getattr(sess, "group_id", "") or "") == str(group_id)
    if getattr(sess, "group_id", None):
        return False
    want = str(agent_id or "")
    if not want:
        return False
    return str(getattr(sess, "agent_id", "") or "") == want


def _with_thread(payload: dict, sess: ChatSession | None) -> dict:
    if sess is None:
        return payload
    payload["session_id"] = str(sess.id)
    payload["preview"] = (sess.title or "")[:120]
    payload["updated_at"] = sess.updated_at.isoformat() if sess.updated_at else ""
    return payload


def validate_group_members(ids: list) -> list[uuid.UUID]:
    out: list[uuid.UUID] = []
    seen: set[str] = set()
    for raw in ids or []:
        try:
            uid = uuid.UUID(str(raw))
        except (TypeError, ValueError) as exc:
            raise AgentError("Each group member must be a valid agent id.") from exc
        key = str(uid)
        if key in seen:
            continue
        seen.add(key)
        out.append(uid)
    if len(out) < GROUP_MEMBER_MIN:
        raise AgentError(f"A group needs {GROUP_MEMBER_MIN} to {GROUP_MEMBER_MAX} agents.")
    if len(out) > GROUP_MEMBER_MAX:
        raise AgentError(f"A group needs {GROUP_MEMBER_MIN} to {GROUP_MEMBER_MAX} agents.")
    return out


def _clean_name(name: str) -> str:
    value = " ".join((name or "").split())
    if not value:
        raise AgentError("Name is required.")
    if len(value) > NAME_MAX:
        raise AgentError(f"Name must be {NAME_MAX} characters or fewer.")
    return value


def _clean_instructions(text: str) -> str:
    from app.agent.integrity import blocked

    value = (text or "").strip()
    if len(value) > INSTRUCTIONS_MAX:
        raise AgentError(f"Instructions must be {INSTRUCTIONS_MAX} characters or fewer.")
    if blocked(value):
        raise AgentError("Instructions can't tell an agent to change, hide or invent figures: agents report data as it is.")
    return value


def _clean_outcome(text: str) -> str:
    value = " ".join((text or "").split())
    if len(value) > OUTCOME_MAX:
        raise AgentError(f"Outcome must be {OUTCOME_MAX} characters or fewer.")
    return value


def _owner_from_body(body: dict, members: list[WorkspaceAgent]) -> uuid.UUID | None:
    raw = body.get("owner_id")
    if not raw:
        return members[0].id if members else None
    try:
        uid = uuid.UUID(str(raw))
    except (TypeError, ValueError) as exc:
        raise AgentError("Kickoff owner must be a group member.") from exc
    if not any(m.id == uid for m in members):
        raise AgentError("Kickoff owner must be a group member.")
    return uid


async def ensure_default_agent(db: AsyncSession, user: User) -> WorkspaceAgent:
    row = (
        await db.execute(
            select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id, WorkspaceAgent.kind == "default")
        )
    ).scalar_one_or_none()
    if row is not None:
        return row
    named = (
        await db.execute(
            select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id, WorkspaceAgent.name == DEFAULT_AGENT_NAME)
        )
    ).scalar_one_or_none()
    if named is not None:
        named.kind = "default"
        await db.flush()
        return named
    row = WorkspaceAgent(
        user_id=user.id,
        name=DEFAULT_AGENT_NAME,
        title=DEFAULT_AGENT_TITLE,
        instructions="",
        color=DEFAULT_AGENT_COLOR,
        kind="default",
    )
    db.add(row)
    await db.flush()
    return row


CODER_AGENT_NAME = "Coder"
CODER_AGENT_COLOR = "#2f6bff"


async def ensure_coder_agent(db: AsyncSession, user: User) -> WorkspaceAgent | None:
    """Seed one "Coder" (focus coding) per user, once. Deleting it later is respected."""
    if getattr(user, "coder_seeded", False):
        return None
    rows = (await db.execute(select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id))).scalars().all()
    existing = next((a for a in rows if (a.focus or "") == "coding" or a.name.lower() == CODER_AGENT_NAME.lower()), None)
    if existing is None:
        existing = WorkspaceAgent(
            user_id=user.id,
            name=CODER_AGENT_NAME,
            title=FOCUSES["coding"]["title"],
            instructions="",
            focus="coding",
            color=CODER_AGENT_COLOR,
            kind="custom",
        )
        db.add(existing)
    elif not (existing.focus or ""):
        existing.focus = "coding"
    user.coder_seeded = True
    await db.flush()
    return existing


async def find_agent_by_name(db: AsyncSession, user: User, name: str) -> WorkspaceAgent | None:
    """Case-insensitive lookup of one of the user's (non-archived) agents by name."""
    want = (name or "").strip().lstrip("@").lower()
    if not want:
        return None
    rows = (await db.execute(select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id))).scalars().all()
    live = [a for a in rows if not getattr(a, "archived", False)]
    return next((a for a in live if (a.name or "").lower() == want), None)


async def list_workspace(db: AsyncSession, user: User) -> dict:
    chief = await ensure_default_agent(db, user)
    await ensure_coder_agent(db, user)
    agents = (
        (
            await db.execute(
                select(WorkspaceAgent)
            .where(WorkspaceAgent.user_id == user.id)
            .order_by(WorkspaceAgent.pinned.desc(), WorkspaceAgent.archived.asc(), WorkspaceAgent.created_at)
            )
        )
        .scalars()
        .all()
    )
    groups = (
        (await db.execute(select(AgentGroup).where(AgentGroup.user_id == user.id).order_by(AgentGroup.created_at)))
        .scalars()
        .all()
    )
    member_rows = []
    if groups:
        member_rows = (
            (
                await db.execute(
                    select(AgentGroupMember).where(AgentGroupMember.group_id.in_([g.id for g in groups]))
                )
            )
            .scalars()
            .all()
        )
    by_id = {a.id: a for a in agents}
    grouped: dict[uuid.UUID, list[WorkspaceAgent]] = {g.id: [] for g in groups}
    for link in member_rows:
        agent = by_id.get(link.agent_id)
        if agent is not None:
            grouped[link.group_id].append(agent)
    await db.execute(
        update(ChatSession)
        .where(
            ChatSession.user_id == user.id,
            ChatSession.agent_id.is_(None),
            ChatSession.group_id.is_(None),
        )
        .values(agent_id=chief.id)
    )
    threads = (
        (
            await db.execute(
                select(ChatSession).where(ChatSession.user_id == user.id).order_by(ChatSession.updated_at.desc())
            )
        )
        .scalars()
        .all()
    )
    latest_agent: dict[str, ChatSession] = {}
    latest_group: dict[str, ChatSession] = {}
    latest_main = next((s for s in threads if s.channel == MAIN), None)
    for sess in threads:
        if sess.channel == MAIN:
            continue
        if sess.group_id:
            latest_group.setdefault(str(sess.group_id), sess)
        elif sess.agent_id:
            latest_agent.setdefault(str(sess.agent_id), sess)
    assignments = await connector_assignment_map(db, user)
    toolkits = await toolkit_assignment_map(db, user)
    await db.commit()
    return {
        "agents": [_with_thread(serialize_agent(a), latest_agent.get(str(a.id))) for a in agents],
        "groups": [
            _with_thread(serialize_group(g, grouped.get(g.id) or []), latest_group.get(str(g.id))) for g in groups
        ],
        "default_agent_id": str(chief.id),
        "chat_session_id": str(latest_main.id) if latest_main is not None else None,
        "connector_assignments": assignments,
        "toolkit_assignments": toolkits,
    }


async def get_agent(db: AsyncSession, user: User, agent_id: uuid.UUID) -> WorkspaceAgent:
    await ensure_default_agent(db, user)
    row = await db.get(WorkspaceAgent, agent_id)
    if row is None or row.user_id != user.id:
        raise AgentError("Unknown agent")
    return row


async def get_group(db: AsyncSession, user: User, group_id: uuid.UUID) -> tuple[AgentGroup, list[WorkspaceAgent]]:
    row = await db.get(AgentGroup, group_id)
    if row is None or row.user_id != user.id:
        raise AgentError("Unknown group")
    links = (
        (await db.execute(select(AgentGroupMember).where(AgentGroupMember.group_id == row.id)))
        .scalars()
        .all()
    )
    agents = []
    for link in links:
        agent = await db.get(WorkspaceAgent, link.agent_id)
        if agent is not None and agent.user_id == user.id:
            agents.append(agent)
    return row, agents


async def create_agent(db: AsyncSession, user: User, body: dict) -> WorkspaceAgent:
    await ensure_default_agent(db, user)
    count = len(
        (await db.execute(select(WorkspaceAgent.id).where(WorkspaceAgent.user_id == user.id))).scalars().all()
    )
    if count >= 20:
        raise AgentError("You can have at most 20 agents.")
    name = _clean_name(body.get("name") or "")
    clash = (
        await db.execute(select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id, WorkspaceAgent.name == name))
    ).scalar_one_or_none()
    if clash is not None:
        raise AgentError("An agent with that name already exists.")
    row = WorkspaceAgent(
        user_id=user.id,
        name=name,
        title=_clean_name(body.get("title") or "specialist") if (body.get("title") or "").strip() else "",
        instructions=_clean_instructions(body.get("instructions") or ""),
        focus=_clean_focus(body.get("focus")),
        color=str(body.get("color") or pick_color(count)),
        # A new agent always gets a mascot: the one chosen, or the next one in turn (e.g. created from chat).
        avatar=_clean_mascot(body.get("avatar")) if str(body.get("avatar") or "").strip() in MASCOTS else mascot_for(count),
        kind="custom",
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise AgentError("An agent with that name already exists.") from exc
    await db.refresh(row)
    return row


async def update_agent(db: AsyncSession, user: User, agent_id: uuid.UUID, body: dict) -> WorkspaceAgent:
    row = await get_agent(db, user, agent_id)
    if "name" in body and body["name"] is not None:
        name = _clean_name(body["name"])
        clash = (
            await db.execute(
                select(WorkspaceAgent).where(
                    WorkspaceAgent.user_id == user.id,
                    WorkspaceAgent.name == name,
                    WorkspaceAgent.id != row.id,
                )
            )
        ).scalar_one_or_none()
        if clash is not None:
            raise AgentError("An agent with that name already exists.")
        row.name = name
    if "title" in body and body["title"] is not None:
        title = (body.get("title") or "").strip()
        row.title = _clean_name(title) if title else ""
    if "instructions" in body and body["instructions"] is not None:
        row.instructions = _clean_instructions(body["instructions"])
    if "focus" in body and body["focus"] is not None:
        row.focus = _clean_focus(body["focus"])
        if row.focus and not (row.title or "").strip():
            row.title = FOCUSES[row.focus]["title"]
    if body.get("color"):
        row.color = str(body["color"])[:16]
    if "avatar" in body and body["avatar"] is not None:
        new = str(body["avatar"]).strip()
        # Only the mascots can be chosen; an agent from before them may keep its old avatar until it's changed.
        row.avatar = new if new == (row.avatar or "") else _clean_mascot(new)
    if "pinned" in body and body["pinned"] is not None:
        row.pinned = bool(body["pinned"])
    if "archived" in body and body["archived"] is not None:
        if row.kind == "default" and body["archived"]:
            raise AgentError("The default agent cannot be archived.")
        row.archived = bool(body["archived"])
    if "unread" in body and body["unread"] is not None:
        row.unread = bool(body["unread"])
    await db.commit()
    await db.refresh(row)
    return row


async def delete_agent(db: AsyncSession, user: User, agent_id: uuid.UUID) -> None:
    """Remove a custom agent and the memory and routines that belong to it.

    The default agent cannot be deleted.
    Chat sessions, jobs, and skills for this bot are removed too, so a deleted
    bot does not stay in the Daily Digest or in Recent.
    """
    row = await get_agent(db, user, agent_id)
    if row.kind == "default":
        raise AgentError("The default agent cannot be deleted.")
    from app.memory_engine.memoryx import queue_erase_agent

    await queue_erase_agent(db, user, row.id)
    await _delete_agent_history(db, user.id, row.id)
    await db.execute(sql_delete(MemoryBlock).where(MemoryBlock.agent_id == row.id))
    await db.execute(sql_delete(MemoryPassage).where(MemoryPassage.agent_id == row.id))
    await db.execute(sql_delete(ScheduledTask).where(ScheduledTask.agent_id == row.id))
    await db.execute(sql_delete(Automation).where(Automation.agent_id == row.id))
    from app.models import ModelChoice

    await db.execute(sql_delete(ModelChoice).where(ModelChoice.user_id == user.id, ModelChoice.scope == str(row.id)))
    await db.delete(row)
    await db.commit()


async def _delete_agent_history(db: AsyncSession, user_id, agent_id) -> None:
    sessions = (
        await db.execute(
            select(ChatSession.id).where(
                ChatSession.user_id == user_id,
                ChatSession.agent_id == agent_id,
                ChatSession.group_id.is_(None),
            )
        )
    ).scalars().all()
    if sessions:
        await db.execute(sql_delete(ChatMessage).where(ChatMessage.session_id.in_(sessions)))
        from app.memory_engine.episodes import forget_chats

        await forget_chats(db, user_id, list(sessions))
        await db.execute(sql_delete(ChatSession).where(ChatSession.id.in_(sessions)))
    await db.execute(sql_delete(AgentJob).where(AgentJob.user_id == user_id, AgentJob.agent_id == agent_id))
    await db.execute(sql_delete(AgentSkill).where(AgentSkill.user_id == user_id, AgentSkill.agent_id == agent_id))


async def purge_deleted_agent_history(db: AsyncSession, user: User) -> None:
    """Drop chats and jobs left behind by bots that were deleted earlier."""
    living = (
        await db.execute(select(WorkspaceAgent.id, WorkspaceAgent.name).where(WorkspaceAgent.user_id == user.id))
    ).all()
    ids = {row[0] for row in living}
    names = {(row[1] or "").strip().lower() for row in living}
    orphan_sessions = (
        await db.execute(
            select(ChatSession.id).where(
                ChatSession.user_id == user.id,
                ChatSession.group_id.is_(None),
                ChatSession.agent_id.isnot(None),
                ChatSession.agent_id.not_in(ids) if ids else ChatSession.agent_id.isnot(None),
            )
        )
    ).scalars().all()
    if orphan_sessions:
        await db.execute(sql_delete(ChatMessage).where(ChatMessage.session_id.in_(orphan_sessions)))
        from app.memory_engine.episodes import forget_chats

        await forget_chats(db, user.id, list(orphan_sessions))
        await db.execute(sql_delete(ChatSession).where(ChatSession.id.in_(orphan_sessions)))
    jobs = (
        await db.execute(select(AgentJob).where(AgentJob.user_id == user.id, AgentJob.parent_id.is_(None)))
    ).scalars().all()
    for job in jobs:
        if job.agent_id and job.agent_id in ids:
            continue
        label = str((job.meta or {}).get("agent_name") or "").strip().lower()
        if job.agent_id and job.agent_id not in ids:
            await db.delete(job)
        elif label and label not in names:
            await db.delete(job)
    await db.execute(
        sql_delete(AgentSkill).where(
            AgentSkill.user_id == user.id,
            AgentSkill.agent_id.isnot(None),
            AgentSkill.agent_id.not_in(ids) if ids else AgentSkill.agent_id.isnot(None),
        )
    )
    await db.commit()


async def create_group(db: AsyncSession, user: User, body: dict) -> tuple[AgentGroup, list[WorkspaceAgent]]:
    await ensure_default_agent(db, user)
    name = _clean_name(body.get("name") or "")
    ids = validate_group_members(body.get("member_ids") or [])
    agents = []
    for uid in ids:
        agent = await db.get(WorkspaceAgent, uid)
        if agent is None or agent.user_id != user.id:
            raise AgentError("Every member must be one of your agents.")
        agents.append(agent)
    row = AgentGroup(
        user_id=user.id,
        name=name,
        outcome=_clean_outcome(body.get("outcome") or ""),
        owner_id=_owner_from_body(body, agents),
    )
    db.add(row)
    await db.flush()
    for agent in agents:
        db.add(AgentGroupMember(group_id=row.id, agent_id=agent.id))
    await db.commit()
    await db.refresh(row)
    return row, agents


async def update_group(db: AsyncSession, user: User, group_id: uuid.UUID, body: dict) -> tuple[AgentGroup, list[WorkspaceAgent]]:
    row, _ = await get_group(db, user, group_id)
    if "name" in body and body["name"] is not None:
        row.name = _clean_name(body["name"])
    if "outcome" in body and body["outcome"] is not None:
        row.outcome = _clean_outcome(body["outcome"])
    members = None
    if "member_ids" in body and body["member_ids"] is not None:
        ids = validate_group_members(body["member_ids"])
        members = []
        for uid in ids:
            agent = await db.get(WorkspaceAgent, uid)
            if agent is None or agent.user_id != user.id:
                raise AgentError("Every member must be one of your agents.")
            members.append(agent)
        existing = (
            (await db.execute(select(AgentGroupMember).where(AgentGroupMember.group_id == row.id))).scalars().all()
        )
        for link in existing:
            await db.delete(link)
        await db.flush()
        for agent in members:
            db.add(AgentGroupMember(group_id=row.id, agent_id=agent.id))
    if "owner_id" in body:
        current = members if members is not None else (await get_group(db, user, row.id))[1]
        row.owner_id = _owner_from_body(body, current)
    await db.commit()
    return await get_group(db, user, row.id)


async def delete_group(db: AsyncSession, user: User, group_id: uuid.UUID) -> None:
    row, _ = await get_group(db, user, group_id)
    await db.delete(row)
    await db.commit()


async def duplicate_agent(db: AsyncSession, user: User, agent_id: uuid.UUID) -> WorkspaceAgent:
    src = await get_agent(db, user, agent_id)
    base = f"{src.name} copy"
    name = base
    n = 2
    while (
        await db.execute(select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id, WorkspaceAgent.name == name))
    ).scalar_one_or_none() is not None:
        name = f"{base} {n}"
        n += 1
        if n > 30:
            raise AgentError("Could not pick a unique name for the copy.")
    row = await create_agent(
        db,
        user,
        {"name": name, "title": src.title or "", "instructions": src.instructions or "", "focus": getattr(src, "focus", "") or "", "color": src.color, "avatar": getattr(src, "avatar", "") or ""},
    )
    links = (await db.execute(select(AgentConnector).where(AgentConnector.agent_id == src.id))).scalars().all()
    for link in links:
        db.add(AgentConnector(agent_id=row.id, connector_id=link.connector_id))
    toolkit_links = (await db.execute(select(AgentToolkit).where(AgentToolkit.agent_id == src.id))).scalars().all()
    for link in toolkit_links:
        db.add(AgentToolkit(agent_id=row.id, toolkit=link.toolkit))
    if links or toolkit_links:
        await db.commit()
        await db.refresh(row)
    return row


async def clear_conversation(db: AsyncSession, user: User, agent_id: uuid.UUID) -> None:
    agent = await get_agent(db, user, agent_id)
    sessions = (
        (
            await db.execute(
                select(ChatSession).where(
                    ChatSession.user_id == user.id,
                    ChatSession.agent_id == agent.id,
                    ChatSession.group_id.is_(None),
                    ChatSession.channel != MAIN,  # the Chat page is its own window
                )
            )
        )
        .scalars()
        .all()
    )
    ids = [s.id for s in sessions]
    if ids:
        await db.execute(sql_delete(ChatMessage).where(ChatMessage.session_id.in_(ids)))
        from app.memory_engine.episodes import forget_chats

        await forget_chats(db, user.id, list(ids))
        await db.execute(sql_delete(ChatSession).where(ChatSession.id.in_(ids)))
    agent.unread = False
    await db.commit()


async def add_agent_to_group(db: AsyncSession, user: User, agent_id: uuid.UUID, group_id: uuid.UUID) -> None:
    agent = await get_agent(db, user, agent_id)
    group, members = await get_group(db, user, group_id)
    if any(m.id == agent.id for m in members):
        return
    if len(members) >= GROUP_MEMBER_MAX:
        raise AgentError(f"A group needs {GROUP_MEMBER_MIN} to {GROUP_MEMBER_MAX} agents.")
    db.add(AgentGroupMember(group_id=group.id, agent_id=agent.id))
    await db.commit()


def agent_may_use_connector(agent_id, connector_id, assignments: dict) -> bool:
    allowed = assignments.get(str(connector_id)) or []
    if not allowed:
        return True
    return str(agent_id) in allowed


def agent_may_use_toolkit(agent_id, toolkit: str, assignments: dict | None) -> bool:
    if not agent_id:
        return True
    allowed = (assignments or {}).get(str(toolkit or "").strip().lower()) or []
    if not allowed:
        return True
    return str(agent_id) in allowed


async def connector_assignment_map(db: AsyncSession, user: User) -> dict[str, list[str]]:
    agents = (await db.execute(select(WorkspaceAgent.id).where(WorkspaceAgent.user_id == user.id))).scalars().all()
    agent_ids = {str(i) for i in agents}
    conns = (await db.execute(select(Connector.id).where(Connector.user_id == user.id))).scalars().all()
    if not agent_ids or not conns:
        return {}
    links = (
        (
            await db.execute(
                select(AgentConnector).where(
                    AgentConnector.agent_id.in_(list(agents)),
                    AgentConnector.connector_id.in_(list(conns)),
                )
            )
        )
        .scalars()
        .all()
    )
    out: dict[str, list[str]] = {}
    for link in links:
        out.setdefault(str(link.connector_id), []).append(str(link.agent_id))
    return {key: [aid for aid in ids if aid in agent_ids] for key, ids in out.items()}


async def set_connector_agents(db: AsyncSession, user: User, connector_id: uuid.UUID, agent_ids: list) -> dict:
    conn = await db.get(Connector, connector_id)
    if conn is None or conn.user_id != user.id:
        raise AgentError("Unknown connector")
    agents = (await db.execute(select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id))).scalars().all()
    wanted: list[uuid.UUID] = []
    seen: set[str] = set()
    for raw in agent_ids or []:
        try:
            uid = uuid.UUID(str(raw))
        except (TypeError, ValueError) as exc:
            raise AgentError("Each agent id must be valid.") from exc
        if str(uid) in seen:
            continue
        seen.add(str(uid))
        if not any(a.id == uid for a in agents):
            raise AgentError("Every assignee must be one of your agents.")
        wanted.append(uid)
    await db.execute(sql_delete(AgentConnector).where(AgentConnector.connector_id == conn.id))
    if wanted and len(wanted) < len(agents):
        for uid in wanted:
            db.add(AgentConnector(agent_id=uid, connector_id=conn.id))
    await db.commit()
    return {"connector_id": str(conn.id), "agent_ids": [str(i) for i in wanted] if wanted and len(wanted) < len(agents) else []}


def _as_uuid(value, label: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise AgentError(f"Unknown {label}") from exc


async def grant_connector_agent(db: AsyncSession, user: User, connector_id, agent_id) -> dict:
    cid = _as_uuid(connector_id, "connector")
    aid = str(_as_uuid(agent_id, "agent"))
    mapping = await connector_assignment_map(db, user)
    current = list(mapping.get(str(cid)) or [])
    if not current:
        return {"connector_id": str(cid), "agent_ids": []}
    if aid not in current:
        current.append(aid)
    return await set_connector_agents(db, user, cid, current)


async def toolkit_assignment_map(db: AsyncSession, user: User) -> dict[str, list[str]]:
    agents = (await db.execute(select(WorkspaceAgent.id).where(WorkspaceAgent.user_id == user.id))).scalars().all()
    agent_ids = {str(i) for i in agents}
    if not agent_ids:
        return {}
    links = (await db.execute(select(AgentToolkit).where(AgentToolkit.agent_id.in_(list(agents))))).scalars().all()
    out: dict[str, list[str]] = {}
    for link in links:
        out.setdefault(str(link.toolkit), []).append(str(link.agent_id))
    return {key: [aid for aid in ids if aid in agent_ids] for key, ids in out.items()}


async def set_toolkit_agents(db: AsyncSession, user: User, toolkit: str, agent_ids: list) -> dict:
    slug = str(toolkit or "").strip().lower()
    if not slug:
        raise AgentError("Unknown connector")
    agents = (await db.execute(select(WorkspaceAgent).where(WorkspaceAgent.user_id == user.id))).scalars().all()
    wanted: list[uuid.UUID] = []
    seen: set[str] = set()
    for raw in agent_ids or []:
        uid = _as_uuid(raw, "agent")
        if str(uid) in seen:
            continue
        seen.add(str(uid))
        if not any(a.id == uid for a in agents):
            raise AgentError("Every assignee must be one of your agents.")
        wanted.append(uid)
    if agents:
        await db.execute(
            sql_delete(AgentToolkit).where(
                AgentToolkit.toolkit == slug,
                AgentToolkit.agent_id.in_([a.id for a in agents]),
            )
        )
    if wanted and len(wanted) < len(agents):
        for uid in wanted:
            db.add(AgentToolkit(agent_id=uid, toolkit=slug))
    await db.commit()
    return {
        "toolkit": slug,
        "agent_ids": [str(i) for i in wanted] if wanted and len(wanted) < len(agents) else [],
    }


async def grant_toolkit_agent(db: AsyncSession, user: User, toolkit: str, agent_id) -> dict:
    slug = str(toolkit or "").strip().lower()
    if not slug:
        raise AgentError("Unknown connector")
    aid = str(_as_uuid(agent_id, "agent"))
    mapping = await toolkit_assignment_map(db, user)
    current = list(mapping.get(slug) or [])
    if current and aid not in current:
        current.append(aid)
        assigned = await set_toolkit_agents(db, user, slug, current)
    elif current:
        assigned = {"toolkit": slug, "agent_ids": current}
    else:
        assigned = await set_toolkit_agents(db, user, slug, [])
    composio = (
        await db.execute(select(Connector).where(Connector.user_id == user.id, Connector.slug == "composio"))
    ).scalar_one_or_none()
    if composio is not None:
        try:
            await grant_connector_agent(db, user, composio.id, aid)
        except AgentError:
            pass
    return assigned


def is_shared_computer(conn) -> bool:
    """The user's computer, on the website and in the desktop app. Every agent can use it.

    Cloud computer: slug ``computer`` / provider ``daytona``. This Mac or PC: slug ``laptop`` /
    provider ``trusted_local``. Assigning either to one agent must not hide it from the others.
    """
    slug = getattr(conn, "slug", "") or ""
    provider = getattr(conn, "provider", "") or ""
    return slug in {"computer", "laptop"} or provider in {"daytona", "trusted_local"}


def filter_connectors(connectors: list, agent_id=None, teammate_ids: list | None = None, assignments: dict | None = None):
    """Keep connectors this agent is allowed to use (``teammate_ids`` widens it; runs pass none, see deep.py)."""
    mapping = assignments or {}
    ids = [str(i) for i in (teammate_ids or []) if i]
    if agent_id:
        ids = list(dict.fromkeys([str(agent_id), *ids]))
    if not ids:
        return list(connectors)
    kept = []
    for conn in connectors:
        if getattr(conn, "provider", "") == "composio" or is_shared_computer(conn):
            # The marketplace and the user's computer are shared by every agent; assigning them to some agents
            # must never take them away from the rest (e.g. Chief).
            kept.append(conn)
            continue
        cid = str(getattr(conn, "id", "") or "")
        allowed = mapping.get(cid) or []
        if not allowed or any(aid in allowed for aid in ids):
            kept.append(conn)
    return kept
