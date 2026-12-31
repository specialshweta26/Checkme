"""What a chat turn is given of the conversation so far (docs/CHAT.md "Long chats").

Everything since the last summary goes in word for word, so a follow-up about something said 5 or 50 messages ago needs no
lookup. Only when that grows past ``history_chars`` is the oldest half folded into the chat's running summary
(app/agent/thread_summary.py), after the reply is out. The start of what the model reads stays the same between turns, so
its prompt cache keeps working.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from types import SimpleNamespace
from typing import Any

from sqlalchemy import cast, func, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ChatMessage, ChatSession

log = logging.getLogger(__name__)

ROLES = ("user", "assistant")
MAX_ROWS = 600
OVER = 1.5  # until a fold has worked, at most this much more than the budget is sent
FOLD_ROUNDS = 5


def _size(role: str, content: str | None) -> int:
    """About what the model gets of an older message (deep.shorten_old cuts the long ones)."""
    from app.agent.deep import OLD_REPLY_CHARS, OLD_USER_CHARS

    return min(len(content or ""), OLD_USER_CHARS if role == "user" else OLD_REPLY_CHARS)


def _after(session_id, upto: int):
    return ChatMessage.session_id == session_id, ChatMessage.role.in_(ROLES), ChatMessage.id > upto


def _upto(state: dict | None) -> int:
    from app.agent import thread_summary

    return int(thread_summary.current(SimpleNamespace(state=state)).get("upto") or 0)


async def recent(db: AsyncSession, sess: ChatSession) -> list[Any]:
    """The messages this turn reads, newest first: the last few with their full record, older ones as text and files."""
    from app.config import get_settings

    s = get_settings()
    # The last few come even when they are in the summary already: the turn reads their tool records and approvals.
    rows = list(
        (
            await db.execute(select(ChatMessage).where(ChatMessage.session_id == sess.id, ChatMessage.role.in_(ROLES))
                             .order_by(ChatMessage.id.desc()).limit(s.history_messages))
        ).scalars().all()
    )  # fmt: skip
    if len(rows) < s.history_messages:
        return rows
    # A message's record can be large, so only its files are read for the older ones.
    older = (
        await db.execute(
            select(ChatMessage.id, ChatMessage.role, ChatMessage.content, ChatMessage.meta["uploads"].label("uploads"))
            .where(*_after(sess.id, _upto(sess.state)), ChatMessage.id < rows[-1].id).order_by(ChatMessage.id.desc()).limit(MAX_ROWS)
        )
    ).all()  # fmt: skip
    left = s.history_chars * OVER - sum(_size(r.role, r.content) for r in rows)
    for r in older:
        left -= _size(r.role, r.content)
        if left < 0:
            break
        rows.append(SimpleNamespace(id=r.id, role=r.role, content=r.content, meta={"uploads": r.uploads} if r.uploads else {}))
    return rows


async def fold(session_factory: Any, user_id: uuid.UUID, session_id: uuid.UUID) -> int:
    """After a reply: when the chat has outgrown the budget, put its oldest part into the summary. Returns how many messages
    were folded. Never raises; a fold that fails is tried again after the next reply."""
    from app.agent import thread_summary
    from app.agent.meter import metered
    from app.config import get_settings
    from app.models import User, WorkspaceAgent

    s = get_settings()
    folded = 0
    try:
        if not s.thread_summary:
            return 0
        for _ in range(FOLD_ROUNDS):
            async with session_factory() as db:
                sess = await db.get(ChatSession, session_id)
                if sess is None or sess.user_id != user_id:
                    return folded
                have = thread_summary.current(sess)
                sizes = (
                    await db.execute(select(ChatMessage.id, ChatMessage.role, func.length(ChatMessage.content))
                                     .where(*_after(session_id, _upto(sess.state))).order_by(ChatMessage.id))
                ).all()  # fmt: skip
                from app.agent.deep import OLD_REPLY_CHARS, OLD_USER_CHARS

                sized = [(i, min(n or 0, OLD_USER_CHARS if role == "user" else OLD_REPLY_CHARS)) for i, role, n in sizes]
                total = sum(n for _, n in sized)
                if total <= (s.history_chars if not folded else s.history_chars // 2):
                    return folded
                last = 0
                for count, (mid, n) in enumerate(sized[: -s.history_messages]):
                    if total <= s.history_chars // 2 or count >= thread_summary.MAX_FOLD:
                        break
                    total, last = total - n, mid
                if not last:
                    return folded
                rows = (
                    await db.execute(select(ChatMessage).where(*_after(session_id, _upto(sess.state)), ChatMessage.id <= last).order_by(ChatMessage.id))
                ).scalars().all()  # fmt: skip
                user = await db.get(User, user_id)
                agent = await db.get(WorkspaceAgent, sess.agent_id) if sess.agent_id else None
                with metered(user_id, "memory"):
                    entry = await asyncio.wait_for(thread_summary.fold_rows(have, list(rows), db, user, agent), 60)
                if entry is None:
                    return folded
                # Only this key: a turn that started meanwhile keeps what it wrote.
                await db.execute(update(ChatSession).where(ChatSession.id == session_id).values(
                    state=func.coalesce(ChatSession.state, cast({}, JSONB)).op("||")(cast({thread_summary.KEY: entry}, JSONB)),
                    updated_at=ChatSession.updated_at))  # fmt: skip
                await db.commit()
                folded += len(rows)
    except Exception:  # noqa: BLE001 - the chat works without it
        log.warning("chat fold skipped", exc_info=True)
    return folded
