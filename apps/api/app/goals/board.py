"""A shared task board per conversation (docs/GOALS.md "Task board").

The user and the agent work on the same cards. Each card has a short id per conversation (``c1``, ``c2``), a title,
a status, and optional plan, acceptance criteria, assignee, notes and evidence.

- Statuses: ``todo | in_progress | awaiting_approval | ready | blocked | done | rejected``.
- The agent can add and update cards but never delete them (it has no delete tool). The user can delete.
- A card waiting for approval is the user's to decide: the agent can't move it out of ``awaiting_approval``.
- At most ``MAX_CARDS`` cards per conversation.

This is not LangChain's ``write_todos`` (the model's private scratch list): the board is stored, shown beside the chat
and survives the turn.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import BoardCard

STATUSES = ("todo", "in_progress", "awaiting_approval", "ready", "blocked", "done", "rejected")
OPEN = ("todo", "in_progress", "awaiting_approval", "ready", "blocked")
MAX_CARDS = 60
MAX_TITLE = 300
MAX_FIELD = 4000
FIELDS = ("plan", "acceptance", "assignee", "notes", "evidence")
CONTEXT_CHARS = 1200


class BoardError(ValueError):
    pass


def clean_title(text: str) -> str:
    out = " ".join(str(text or "").split())
    if not out:
        raise BoardError("A card needs a title.")
    return out[:MAX_TITLE]


def _field(name: str, value) -> str:
    limit = 100 if name == "assignee" else MAX_FIELD
    return str(value or "").strip()[:limit]


def serialize(card: BoardCard) -> dict:
    return {
        "id": card.short_id,
        "title": card.title,
        "status": card.status,
        "plan": card.plan or "",
        "acceptance": card.acceptance or "",
        "assignee": card.assignee or "",
        "notes": card.notes or "",
        "evidence": card.evidence or "",
        "created_by": card.created_by,
        "position": card.position,
        "updated_at": card.updated_at.isoformat() if card.updated_at else None,
    }


async def list_cards(db: AsyncSession, user_id: uuid.UUID, session_id) -> list[BoardCard]:
    rows = (
        await db.execute(
            select(BoardCard).where(BoardCard.session_id == session_id, BoardCard.user_id == user_id)
            .order_by(BoardCard.position.asc(), BoardCard.id.asc())
        )
    ).scalars().all()  # fmt: skip
    return list(rows)


async def get_card(db: AsyncSession, user_id: uuid.UUID, session_id, short_id: str) -> BoardCard | None:
    key = str(short_id or "").strip().lower()
    return (
        await db.execute(
            select(BoardCard).where(BoardCard.session_id == session_id, BoardCard.user_id == user_id, BoardCard.short_id == key)
        )
    ).scalar_one_or_none()


def _next_number(ids: list[str]) -> int:
    nums = [int(m.group(1)) for i in ids if (m := re.fullmatch(r"c(\d+)", i or ""))]
    return (max(nums) + 1) if nums else 1


async def add_card(db: AsyncSession, user_id: uuid.UUID, session_id, title: str, *, status: str = "todo",
                   created_by: str = "user", **fields) -> BoardCard:  # fmt: skip
    body = clean_title(title)
    if status not in STATUSES:
        raise BoardError(f"Status is one of {', '.join(STATUSES)}.")
    for attempt in range(3):
        rows = (await db.execute(select(BoardCard.short_id, BoardCard.position).where(BoardCard.session_id == session_id))).all()
        if len(rows) >= MAX_CARDS:
            raise BoardError(f"A board holds at most {MAX_CARDS} cards.")
        card = BoardCard(
            session_id=session_id, user_id=user_id, short_id=f"c{_next_number([r[0] for r in rows])}", title=body,
            status=status, created_by="agent" if created_by == "agent" else "user",
            position=(max((r[1] or 0) for r in rows) + 1) if rows else 0,
            **{k: _field(k, fields.get(k)) for k in FIELDS},
        )  # fmt: skip
        db.add(card)
        try:
            await db.commit()
        except IntegrityError:  # the user and the agent added a card at the same moment: take the next id
            await db.rollback()
            if attempt == 2:
                raise
            continue
        await db.refresh(card)
        return card
    raise BoardError("Couldn't add the card.")  # pragma: no cover


async def update_card(db: AsyncSession, user_id: uuid.UUID, session_id, short_id: str, *, by: str = "user",
                      title: str | None = None, status: str | None = None, position: int | None = None,
                      **fields) -> BoardCard:  # fmt: skip
    card = await get_card(db, user_id, session_id, short_id)
    if card is None:
        raise BoardError(f"No card {short_id!r} on this board.")
    if status is not None:
        if status not in STATUSES:
            raise BoardError(f"Status is one of {', '.join(STATUSES)}.")
        if by == "agent" and card.status == "awaiting_approval" and status != "awaiting_approval":
            raise BoardError("This card is waiting for the user's approval. Ask them; only they can move it on.")
        card.status = status
    if title is not None:
        card.title = clean_title(title)
    if position is not None:
        card.position = int(position)
    for key in FIELDS:
        if fields.get(key) is not None:
            card.__setattr__(key, _field(key, fields[key]))
    card.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(card)
    return card


async def delete_card(db: AsyncSession, user_id: uuid.UUID, session_id, short_id: str) -> bool:
    card = await get_card(db, user_id, session_id, short_id)
    if card is None:
        return False
    await db.delete(card)
    await db.commit()
    return True


async def counts(db: AsyncSession, user_id: uuid.UUID, session_id) -> dict:
    rows = (
        await db.execute(
            select(BoardCard.status, func.count()).where(BoardCard.session_id == session_id, BoardCard.user_id == user_id)
            .group_by(BoardCard.status)
        )
    ).all()  # fmt: skip
    return {status: int(n) for status, n in rows}


def context_block(cards: list[BoardCard], limit: int = CONTEXT_CHARS) -> str:
    """Open cards for the turn's context (finished ones are only counted), so the agent keeps the board current."""
    if not cards:
        return ""
    open_cards = [c for c in cards if c.status in OPEN]
    closed = len(cards) - len(open_cards)
    head = "## This conversation's task board (shared with the user; keep it current with todo_update)"
    lines = [head]
    used = len(head)
    for card in open_cards:
        who = f" @{card.assignee}" if card.assignee else ""
        line = f"- [{card.short_id}] {card.status}: {card.title[:140]}{who}"
        if used + len(line) + 1 > limit:
            lines.append("- …more: todo_list")
            break
        lines.append(line)
        used += len(line) + 1
    if closed:
        lines.append(f"({closed} done or rejected)")
    return "\n".join(lines)
