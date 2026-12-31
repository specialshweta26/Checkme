"""Nudges (docs/NUDGES.md): settings, quiet hours, creating a nudge once, and what the user does with one.

A nudge is created with ``add``: an INSERT … ON CONFLICT DO NOTHING on ``(user_id, dedupe_key)``, so a scan that runs
twice, or on two workers at once, still makes one row. The key names the thing *and* the moment (a commitment's id
and its due date, a meeting's id and its start, a goal and the week), so a changed due date or a moved meeting makes
a new nudge while the same one never repeats.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Nudge, NudgeState

KINDS = ("digest", "commitment", "bill", "meeting", "brief", "goal", "task", "reminder")
KIND_LABELS = {
    "digest": "Your day: a morning and an evening update",
    "commitment": "Commitments coming due",
    "bill": "Bills and renewals coming due",
    "meeting": "Meetings about to start",
    "brief": "Prepare a brief before a meeting",
    "goal": "Your goals: check-ins and progress",
    "task": "Work waiting for you",
    "reminder": "Reminders you set",
}
DEFAULTS = {
    "on": True,
    "kinds": {k: True for k in KINDS},
    "quiet": True,
    "quiet_start": "22:00",
    "quiet_end": "08:00",
    "desktop": True,
    "channel": True,
    "web": True,  # Web Push to browsers and phones that turned it on
    "meeting_lead": 10,  # minutes before a meeting
    "brief_lead": 60,  # minutes before a meeting with other people
}
OPEN = ("pending", "sent")
SNOOZE_CHOICES = {"1h": timedelta(hours=1), "3h": timedelta(hours=3)}
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
MAX_TITLE = 300
_CHAT_ID = re.compile(r"[?&](?:c|conversation)=([0-9a-f-]{36})", re.I)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz or "Asia/Kolkata")
    except Exception:  # noqa: BLE001
        return ZoneInfo("Asia/Kolkata")


def clean_time(value: str) -> str:
    m = _TIME.match(str(value or "").strip())
    if not m:
        raise ValueError("Pick a time like 22:00.")
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def clip(text, n: int) -> str:
    out = " ".join(str(text or "").split())
    return out if len(out) <= n else out[: n - 1] + "…"


# ---------------------------------------------------------------- settings


def settings_of(state: NudgeState | None) -> dict:
    raw = dict((state.settings if state is not None else None) or {})
    out = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS and k != "kinds"}}
    out["kinds"] = {k: (raw.get("kinds") or {}).get(k, True) is not False for k in KINDS}
    for k in ("on", "quiet", "desktop", "channel", "web"):
        out[k] = out[k] is not False
    for k, lo, hi in (("meeting_lead", 1, 120), ("brief_lead", 10, 24 * 60)):
        try:
            out[k] = max(lo, min(hi, int(out[k])))
        except (TypeError, ValueError):
            out[k] = DEFAULTS[k]
    return out


def kind_on(settings: dict, kind: str) -> bool:
    return bool(settings.get("on")) and bool((settings.get("kinds") or {}).get(kind, True))


async def get_state(db: AsyncSession, user_id, *, lock: bool = False) -> NudgeState:
    await db.execute(pg_insert(NudgeState).values(user_id=user_id, settings={}, error="")
                     .on_conflict_do_nothing(index_elements=["user_id"]))  # fmt: skip
    q = select(NudgeState).where(NudgeState.user_id == user_id)
    if lock:
        q = q.with_for_update()
    return (await db.execute(q)).scalar_one()


async def save_settings(db: AsyncSession, user_id, patch: dict) -> dict:
    state = await get_state(db, user_id, lock=True)
    raw = dict(state.settings or {})
    for k in ("on", "quiet", "desktop", "channel", "web"):
        if patch.get(k) is not None:
            raw[k] = bool(patch[k])
    for k in ("quiet_start", "quiet_end"):
        if patch.get(k) is not None:
            raw[k] = clean_time(patch[k])
    for k in ("meeting_lead", "brief_lead"):
        if patch.get(k) is not None:
            raw[k] = int(patch[k])
    if isinstance(patch.get("kinds"), dict):
        kinds = dict(raw.get("kinds") or {})
        for k, v in patch["kinds"].items():
            if k not in KINDS:
                raise ValueError(f"Unknown kind {k}.")
            kinds[k] = bool(v)
        raw["kinds"] = kinds
    state.settings = raw
    out = settings_of(state)
    await db.commit()
    return out


# ---------------------------------------------------------------- quiet hours


def _hm(value: str) -> tuple[int, int]:
    h, m = clean_time(value).split(":")
    return int(h), int(m)


def in_quiet(settings: dict, tz: str, when: datetime) -> bool:
    """Whether ``when`` falls in the user's quiet hours (local time; a window like 22:00-08:00 wraps midnight)."""
    if not settings.get("quiet"):
        return False
    try:
        start, end = _hm(settings.get("quiet_start") or "22:00"), _hm(settings.get("quiet_end") or "08:00")
    except ValueError:
        return False
    if start == end:
        return False
    local = when.astimezone(zone(tz))
    now_m, s_m, e_m = local.hour * 60 + local.minute, start[0] * 60 + start[1], end[0] * 60 + end[1]
    return s_m <= now_m < e_m if s_m < e_m else (now_m >= s_m or now_m < e_m)


def quiet_ends(settings: dict, tz: str, when: datetime) -> datetime:
    """The first moment after ``when`` that is outside quiet hours (``when`` itself if it already is)."""
    if not in_quiet(settings, tz, when):
        return when
    h, m = _hm(settings.get("quiet_end") or "08:00")
    local = when.astimezone(zone(tz))
    end = local.replace(hour=h, minute=m, second=0, microsecond=0)
    if end <= local:
        end += timedelta(days=1)
    return end.astimezone(timezone.utc)


def next_morning(settings: dict, tz: str, when: datetime) -> datetime:
    """Tomorrow, when quiet hours end (09:00 if they're off)."""
    h, m = _hm(settings.get("quiet_end") or "08:00") if settings.get("quiet") else (9, 0)
    local = when.astimezone(zone(tz))
    out = (local + timedelta(days=1)).replace(hour=h, minute=m, second=0, microsecond=0)
    return out.astimezone(timezone.utc)


# ---------------------------------------------------------------- create


async def add(
    db: AsyncSession,
    user_id,
    *,
    kind: str,
    key: str,
    title: str,
    body: str = "",
    href: str = "",
    action: str = "Open",
    due_at: datetime | None = None,
    notify_at: datetime | None = None,
    expires_at: datetime | None = None,
    source: dict | None = None,
) -> int | None:
    """Create the nudge unless one with this key exists. Returns its id when it was made now, else None.
    Does not commit."""
    stmt = (
        pg_insert(Nudge)
        .values(
            user_id=user_id, kind=kind, dedupe_key=clip(key, 300), title=clip(title, MAX_TITLE), body=clip(body, 1000),
            href=href[:500], action=clip(action, 40), due_at=due_at, notify_at=notify_at or now_utc(), expires_at=expires_at,
            status="pending", seen=False, snoozes=0, push_state="", delivered={}, source=source or {},
        )
        .on_conflict_do_nothing(constraint="uq_nudges_user_key")
        .returning(Nudge.id)
    )  # fmt: skip
    return (await db.execute(stmt)).scalar_one_or_none()


NEAR = timedelta(hours=2)  # reminders this close may be the same one in other words, or the one being changed


class AlreadySet(Exception):
    """Reminders the user already has around that time. Whoever asked decides by meaning whether this is one of them."""

    def __init__(self, rows: list[Nudge]):
        super().__init__("There are reminders around that time already.")
        self.rows = rows


async def set_reminder(db: AsyncSession, user, text: str, when: datetime, *, href: str = "", source: dict | None = None,
                       replaces: int | None = None, different_from: list[int] | None = None) -> Nudge:  # fmt: skip
    """A plain reminder the user asked for: it fires at ``when``, even in quiet hours (they picked the time).

    ``replaces`` changes that waiting reminder instead of adding one. ``different_from`` (an assistant is asking) names the
    reminders it knows to be about something else; any other one close to ``when`` raises ``AlreadySet``."""
    text = clip(text, 280)
    if not text:
        raise ValueError("Say what to remind you about.")
    if when.tzinfo is None:
        when = when.replace(tzinfo=zone(user.timezone or ""))
    # One at a time per user, so two chats (or two calls in one reply) see each other's reminder. Commit or rollback ends it.
    await get_state(db, user.id, lock=True)
    try:
        waiting = select(Nudge).where(Nudge.user_id == user.id, Nudge.kind == "reminder", Nudge.status == "pending",
                                      Nudge.dedupe_key.like("reminder:%"))  # fmt: skip
        if replaces is not None:
            row = (await db.execute(waiting.where(Nudge.id == replaces).with_for_update())).scalar_one_or_none()
            if row is None:
                raise ValueError("That reminder isn't waiting any more. Set a new one.")
            row.title, row.due_at, row.notify_at = text, when, when
            await db.commit()
            return row
        near = (await db.execute(waiting.where(Nudge.notify_at >= when - NEAR, Nudge.notify_at <= when + NEAR)
                                 .order_by(Nudge.notify_at, Nudge.id))).scalars().all()  # fmt: skip
        for row in near:  # the same words for the same minute
            if row.title.casefold() == text.casefold() and abs(row.notify_at - when) < timedelta(minutes=1):
                await db.commit()
                return row
        if different_from is not None and (unknown := [r for r in near if r.id not in different_from]):
            raise AlreadySet(unknown)
        nid = await add(db, user.id, kind="reminder", key=f"reminder:{uuid.uuid4()}", title=text, body="",
                        href=href or "/digest", action="Open", due_at=when, notify_at=when, source=source or {})  # fmt: skip
        await db.commit()
    except (AlreadySet, ValueError):
        await db.commit()  # nothing was changed; lets the next one in
        raise
    return await db.get(Nudge, nid)


# ---------------------------------------------------------------- what the user does


async def get_own(db: AsyncSession, user_id, nudge_id: int) -> Nudge:
    row = await db.get(Nudge, nudge_id)
    if row is None or row.user_id != user_id:
        raise KeyError("nudge")
    return row


async def snooze(db: AsyncSession, user, nudge_id: int, until: str | datetime) -> Nudge:
    """Back to pending, to come again later: 1h, 3h, tomorrow (morning) or an ISO time."""
    row = await get_own(db, user.id, nudge_id)
    if row.status not in OPEN:
        raise ValueError("This nudge is closed.")
    now = now_utc()
    if isinstance(until, datetime):
        at = until if until.tzinfo else until.replace(tzinfo=timezone.utc)
    elif until in SNOOZE_CHOICES:
        at = now + SNOOZE_CHOICES[until]
    elif until == "tomorrow":
        state = await get_state(db, user.id)
        at = next_morning(settings_of(state), user.timezone or "", now)
    else:
        try:
            at = datetime.fromisoformat(str(until))
        except ValueError as exc:
            raise ValueError("Snooze for 1h, 3h, tomorrow, or give a time.") from exc
        if at.tzinfo is None:
            at = at.replace(tzinfo=zone(user.timezone or ""))
    if at <= now:
        raise ValueError("Pick a time in the future.")
    if row.expires_at is not None and at >= row.expires_at:
        raise ValueError("That's after it stops mattering. Dismiss it instead.")
    row.status, row.notify_at, row.push_state, row.push_at, row.seen = "pending", at, "", None, False
    row.snoozes = int(row.snoozes or 0) + 1
    await db.commit()
    return row


async def close(db: AsyncSession, user, nudge_id: int, how: str) -> Nudge:
    """``dismissed`` (not now, never again) or ``done`` (dealt with: a commitment is closed too)."""
    from app.models import AdminItem, Commitment

    if how not in ("dismissed", "done"):
        raise ValueError("Use dismiss or done.")
    row = await get_own(db, user.id, nudge_id)
    row.status, row.seen = how, True
    if row.push_state in ("due", "held"):
        row.push_state = "skipped"
    if how == "done":
        src = row.source or {}
        if src.get("commitment_id"):
            await db.execute(update(Commitment).where(Commitment.id == int(src["commitment_id"]), Commitment.user_id == user.id)
                             .values(status="done"))  # fmt: skip
        if src.get("admin_item_id"):
            item = await db.get(AdminItem, int(src["admin_item_id"]))
            if item is not None and item.user_id == user.id:
                item.notes = clip(f"{item.notes or ''} [paid/done]", 500)
    # Other open nudges about the same thing (the "due soon" one when the "overdue" one is closed) close with it.
    thing = _thing(row.dedupe_key)
    if thing and how == "done":
        await db.execute(update(Nudge).where(Nudge.user_id == user.id, Nudge.status.in_(OPEN), Nudge.dedupe_key.like(f"{thing}:%"))
                         .values(status="done", seen=True))  # fmt: skip
    await db.commit()
    return row


def _thing(key: str) -> str:
    """The thing a key is about: 'commitment:12' from 'commitment:12:due:2026-…'."""
    parts = (key or "").split(":")
    return ":".join(parts[:2]) if len(parts) > 2 and parts[0] in ("commitment", "bill") else ""


async def mark_seen(db: AsyncSession, user_id) -> int:
    res = await db.execute(update(Nudge).where(Nudge.user_id == user_id, Nudge.status == "sent", Nudge.seen.is_(False)).values(seen=True))
    await db.commit()
    return res.rowcount or 0


async def listing(db: AsyncSession, user_id, *, limit: int = 30) -> dict:
    sent = (
        await db.execute(
            select(Nudge).where(Nudge.user_id == user_id, Nudge.status == "sent").order_by(Nudge.sent_at.desc().nullslast()).limit(limit)
        )
    ).scalars().all()  # fmt: skip
    upcoming = (
        await db.execute(
            select(Nudge).where(Nudge.user_id == user_id, Nudge.status == "pending").order_by(Nudge.notify_at.asc()).limit(limit)
        )
    ).scalars().all()  # fmt: skip
    unseen = (
        await db.execute(select(func.count()).select_from(Nudge).where(Nudge.user_id == user_id, Nudge.status == "sent", Nudge.seen.is_(False)))
    ).scalar_one()
    return {"nudges": [serialize(n) for n in sent], "upcoming": [serialize(n) for n in upcoming], "unseen": int(unseen or 0)}


def open_href(n: Nudge) -> str:
    """Where a notification opens. Lumio's own pages also get the nudge's id, so the page can say what it was about
    (web: NudgeContext). Older rows named a chat ``conversation``; the page reads ``c``."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    href = n.href or "/digest"
    if not href.startswith("/") or href.startswith("//"):
        return href  # a call link or another site opens as it is
    at = urlsplit(href)
    query = [("c" if at.path == "/chat" and k == "conversation" else k, v) for k, v in parse_qsl(at.query) if k != "nudge"]
    return urlunsplit(("", "", at.path, urlencode([*query, *([("nudge", str(n.id))] if n.id else [])]), at.fragment))


async def open_chat(db: AsyncSession, user, *, nudge_id: int | None = None, conversation: str = "") -> str:
    """The chat a notification opens. When the chat it came from was deleted, a new one starts with the notification's own
    words, so the user sees what it was about and the assistant can go on from it. ``conversation`` finds the
    notification by the chat it named, for one delivered before links carried an id."""
    from app.agents.service import MAIN, ensure_default_agent
    from app.models import ChatMessage, ChatSession
    from app.security import random_token

    q = select(Nudge).where(Nudge.user_id == user.id, Nudge.href.like("/chat?%"))
    if nudge_id is not None:
        q = q.where(Nudge.id == nudge_id)
    else:
        named = str(uuid.UUID(str(conversation)))
        q = q.where(Nudge.href.contains(named), Nudge.status == "sent")
    row = (await db.execute(q.order_by(Nudge.sent_at.desc().nullslast()).limit(1).with_for_update())).scalar_one_or_none()
    if row is None:
        raise KeyError("nudge")
    found = _CHAT_ID.search(row.href)
    sess = await db.get(ChatSession, uuid.UUID(found.group(1))) if found else None
    if sess is None or sess.user_id != user.id:
        agent = await ensure_default_agent(db, user)
        sess = ChatSession(user_id=user.id, title=clip(row.title, 80), state={}, agent_id=agent.id, channel=MAIN)
        db.add(sess)
        await db.flush()
        said = f"{'Reminder: ' if row.kind == 'reminder' else ''}**{row.title}**" + (f"\n\n{row.body}" if row.body else "")
        db.add(ChatMessage(session_id=sess.id, user_id=user.id, role="assistant", content=said, request_id=random_token(12),
                           meta={"nudge_id": row.id, "agent_id": str(agent.id)}))  # fmt: skip
        row.href = f"/chat?c={sess.id}"
    row.seen = True
    await db.commit()
    return str(sess.id)


def serialize(n: Nudge) -> dict:
    def iso(v):
        return v.isoformat() if v else None

    return {
        "id": n.id,
        "kind": n.kind,
        "kind_label": KIND_LABELS.get(n.kind, n.kind),
        "title": n.title,
        "body": n.body or "",
        "href": open_href(n) if n.href else "",
        "action": n.action or "Open",
        "status": n.status,
        "seen": bool(n.seen),
        "due_at": iso(n.due_at),
        "notify_at": iso(n.notify_at),
        "sent_at": iso(n.sent_at),
        "snoozes": int(n.snoozes or 0),
        "delivered": n.delivered or {},
    }
