"""Rolling summary for long channel threads (docs/OPENHUMAN_PARITY.md group 4, phase 3).

A channel thread (WhatsApp today) is one conversation that can run for months, but a new job only carries the last
few messages. Every ``EVERY`` messages past the recent window, the older part is folded into a short running summary
kept on the thread (``ChatSession.state["thread_summary"]``): the previous summary plus the messages since, rewritten
by the small model. The newest ``KEEP`` messages are never summarized: they go to the agent word for word.

The summary goes in front of the history a new job starts with, and into triage's context. A summary that can't be
made (no model, timeout) leaves the thread as it was; it is tried again with the next message.

Channels call :func:`refresh` and :func:`with_summary`; nothing here is specific to one platform. Chats in the app use the
same summary, folded by size (app/chat/window.py).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select

log = logging.getLogger(__name__)

KEY = "thread_summary"
KEEP = 8  # newest messages always passed word for word
EVERY = 12  # fold once this many messages have piled up beyond KEEP
MAX_FOLD = 60  # messages folded in one go (a thread that is far behind catches up over several messages)
MAX_SUMMARY = 6000
TIMEOUT_S = 20.0
ROLES = ("user", "assistant")
HEAD = "[Summary of earlier messages in this conversation]"
LOOK_UP = "(It leaves out detail. search_history finds the exact words of any earlier message in this chat.)"
ACK = "Understood, I have the earlier context."

PROMPT = """You keep a running summary of one long chat between a person and their AI assistant, so the assistant can
continue it later without the old messages. Rewrite the summary to include the new messages.
Keep: who the person is and what they want, decisions made, facts and numbers they gave, open tasks and promises,
names, dates and amounts exactly as given, preferences and corrections, and questions either side put off for later, in
their own words. Drop small talk and anything later superseded. Write plain short bullet points, at most
{limit} characters, newest state of each topic only. Never invent anything. Return only the summary."""


def current(sess: Any) -> dict:
    data = (getattr(sess, "state", None) or {}).get(KEY)
    return data if isinstance(data, dict) else {}


def with_summary(sess: Any, history: list[dict]) -> list[dict]:
    """History with the thread's summary in front, as a user/assistant pair so turns still alternate."""
    rest = _without_summary(history)
    text = str(current(sess).get("text") or "").strip()
    if not text:
        return rest
    return [{"role": "user", "content": f"{HEAD}\n{text}\n{LOOK_UP}"}, {"role": "assistant", "content": ACK}, *rest]


def _without_summary(history: list[dict] | None) -> list[dict]:
    """A job's stored history can still hold an older summary pair: drop it, so only the newest is sent."""
    out: list[dict] = []
    skip_ack = False
    for m in history or []:
        content = str(m.get("content") or "")
        if m.get("role") == "user" and content.startswith(HEAD):
            skip_ack = True
            continue
        if skip_ack and m.get("role") == "assistant" and content == ACK:
            skip_ack = False
            continue
        skip_ack = False
        out.append(m)
    return out


async def _messages_after(db, session_id, after_id: int, limit: int) -> list:
    from app.models import ChatMessage

    rows = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id, ChatMessage.id > after_id, ChatMessage.role.in_(ROLES))
        .order_by(ChatMessage.id)
        .limit(limit)
    )
    return list(rows.scalars().all())


async def _count_after(db, session_id, after_id: int) -> int:
    from app.models import ChatMessage

    n = await db.execute(
        select(func.count()).select_from(ChatMessage).where(
            ChatMessage.session_id == session_id, ChatMessage.id > after_id, ChatMessage.role.in_(ROLES)
        )
    )
    return int(n.scalar() or 0)


def _transcript(rows: list) -> str:
    lines = []
    for m in rows:
        text = " ".join(str(m.content or "").split())
        if text:
            lines.append(f"{m.role}: {text[:1200]}")
    return "\n".join(lines)


async def _summarize(previous: str, transcript: str, db: Any, user: Any, agent: Any) -> str:
    from app import llm_gateway
    from app.llm import chat_complete, small_model

    messages = [
        {"role": "system", "content": PROMPT.format(limit=MAX_SUMMARY)},
        {"role": "user", "content": f"<summary_so_far>\n{previous or '(none yet)'}\n</summary_so_far>\n\n<new_messages>\n{transcript}\n</new_messages>"},
    ]
    tokens = await llm_gateway.enter(db, user, agent) if user is not None else []
    try:
        resp = await chat_complete(messages, max_tokens=2200, model=small_model())
    finally:
        llm_gateway.leave(tokens)
    return (resp.choices[0].message.content or "").strip()


async def fold_rows(have: dict, rows: list, db: Any, user: Any, agent: Any) -> dict | None:
    """The thread's summary entry with ``rows`` folded in, or None when the model gave nothing."""
    text = await _summarize(str(have.get("text") or ""), _transcript(rows), db, user, agent)
    if not text:
        return None
    return {"text": text[:MAX_SUMMARY], "upto": rows[-1].id, "messages": int(have.get("messages") or 0) + len(rows),
            "at": datetime.now(timezone.utc).isoformat()}  # fmt: skip


async def refresh(db: Any, sess: Any, *, user: Any = None, agent: Any = None, timeout_s: float = TIMEOUT_S) -> bool:
    """Fold old messages into the summary when enough have piled up. Returns True when the summary changed.
    Never raises; the caller commits."""
    from app.config import get_settings

    if not getattr(get_settings(), "thread_summary", True):
        return False
    try:
        have = current(sess)
        upto = int(have.get("upto") or 0)
        pending = await _count_after(db, sess.id, upto)
        if pending < KEEP + EVERY:
            return False
        rows = await _messages_after(db, sess.id, upto, min(pending - KEEP, MAX_FOLD))
        if not rows:
            return False
        entry = await asyncio.wait_for(fold_rows(have, rows, db, user, agent), timeout_s)
        if entry is None:
            return False
        state = dict(sess.state or {})
        state[KEY] = entry
        sess.state = state  # a new dict, so the JSONB column is saved
        return True
    except Exception as exc:  # noqa: BLE001 - the thread works without a summary
        log.info("thread summary skipped: %s", type(exc).__name__)
        return False
