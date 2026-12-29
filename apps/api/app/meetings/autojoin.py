"""Auto-join (docs/MEETINGS.md "Bot"): once the user turns it on, Lumio's
bot joins every calendar meeting that has a Meet, Zoom, Teams or Webex link, without a click per meeting.

Every couple of minutes the worker reads the calendars of the users who turned it on and gives each meeting that
starts within ``LEAD_S`` (or started less than ``UNDERWAY_S`` ago) a scheduled bot; the bot scheduler
(``bot.scheduler_tick``) then launches it when the meeting starts. A meeting the user skipped, cancelled or deleted is
remembered and never joined again; one that already has a bot is left alone.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from app.meetings import bot

log = logging.getLogger(__name__)

LEAD_S = 600  # give a bot to meetings starting within ten minutes
UNDERWAY_S = 900  # and to ones that started less than fifteen minutes ago
SKIP_KEEP = 200  # skipped meetings remembered per user
EVERY_S = 120


def prefs(user: Any) -> dict:
    return dict(getattr(user, "meeting_prefs", None) or {})


def is_on(user: Any) -> bool:
    return bool(prefs(user).get("bot_auto_join"))


def with_auto(user: Any, on: bool) -> dict:
    """The user's meeting prefs with auto-join turned on or off. No consent box: the bot shows in the call's
    participant list as "Lumio notetaker", so everyone sees it (the user's choice, December 2026)."""
    p = prefs(user)
    p["bot_auto_join"] = bool(on)
    if on:
        p["bot_auto_join_at"] = bot.now_iso()
    return p


def with_skip(user: Any, key: str, skip: bool = True) -> dict:
    p = prefs(user)
    keys = [k for k in (p.get("bot_skip") or []) if k != key]
    if skip and key:
        keys.append(key)
    p["bot_skip"] = keys[-SKIP_KEEP:]
    return p


def event_key(e: dict) -> str:
    """One calendar meeting, the same on every read: its id, else its title and start."""
    eid = str(e.get("event_id") or "").strip()
    if eid:
        return eid[:300]
    return f"{str(e.get('title') or '').strip().lower()}|{e.get('start_iso') or e.get('start') or ''}"[:300]


def _at(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def wanted(events: list[dict], now: datetime, skipped: set[str], taken: set[str]) -> list[tuple[dict, datetime, str, str]]:
    """(event, start, join_url, platform) for each meeting that should get a bot now."""
    out = []
    calls: set[tuple] = set()  # the same call can be in two calendars, or twice in one
    for e in events:
        key = event_key(e)
        if not e.get("join_url") or key in skipped or key in taken:
            continue
        start = _at(e.get("start_iso"))
        if start is None:
            continue
        end = _at(e.get("end_iso"))
        if end is not None and end <= now:
            continue
        if not (now - timedelta(seconds=UNDERWAY_S) <= start <= now + timedelta(seconds=LEAD_S)):
            continue
        try:
            url, platform = bot.clean_join_url(str(e["join_url"]))
        except bot.BotError:
            continue
        if call_key(url, start) in taken or call_key(url, start) in calls:
            continue
        calls.add(call_key(url, start))
        out.append((e, start, url, platform))
    return out


def call_key(url: str, start: datetime) -> str:
    """One call, whichever calendar it came from: its link and start."""
    return f"{url}|{start.astimezone(timezone.utc).isoformat(timespec='minutes')}"


def taken_keys(meetings: list) -> set[str]:
    """Calendar meetings that already have (or had) a bot."""
    out: set[str] = set()
    for m in meetings:
        b = m.bot or {}
        if not b:
            continue
        if b.get("event_key"):
            out.add(str(b["event_key"]))
        if (m.event or {}).get("event_id"):
            out.add(event_key(m.event))
        if b.get("join_url") and _at(b.get("at")):
            out.add(call_key(str(b["join_url"]), _at(b["at"])))
    return out


async def plan_for(db: Any, user: Any, now: datetime | None = None) -> int:
    """Give a scheduled bot to each of this user's meetings that is about to start. Returns how many."""
    from sqlalchemy import select, text

    from app.agent import meter
    from app.meetings import service
    from app.models import Meeting

    now = now or datetime.now(timezone.utc)
    if not is_on(user) or bot.provider() is None or await meter.over_user_cap(db, user):
        return 0
    events, _, _ = await service.upcoming(db, user, hours=1)
    # Two servers plan at once during a deploy: one at a time per user, so a meeting gets one bot.
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"meeting-autojoin:{user.id}"})
    recent = (
        await db.execute(select(Meeting).where(Meeting.user_id == user.id, Meeting.created_at >= now - timedelta(days=2)))
    ).scalars().all()
    live = [m for m in recent if (m.bot or {}).get("state") in bot.LIVE]
    picks = wanted(events, now, set(prefs(user).get("bot_skip") or []), taken_keys(recent))
    made = 0
    for e, start, url, platform in picks:
        if len(live) + made >= 2:
            break
        key = event_key(e)
        prepared = next((m for m in recent if not m.bot and m.status == "planned" and (m.event or {}).get("event_id")
                         and event_key(m.event) == key), None)  # fmt: skip
        m = prepared or Meeting(user_id=user.id, status="planned")
        if prepared is None:
            keep = ("event_id", "title", "start", "end", "timezone", "connector_id", "join_url")
            m.event = {k: str(e[k])[:300] for k in keep if e.get(k)}
            db.add(m)
        m.title = (str(e.get("title") or "").strip()[:300]) or f"{bot.PLATFORM_NAMES[platform]} call"
        m.source = "bot"
        m.bot = {"state": "scheduled", "platform": platform, "join_url": url, "at": start.isoformat(), "note": "",
                 "started_at": None, "auto": True, "event_key": key, "end_at": str(e.get("end_iso") or "")}  # fmt: skip
        made += 1
    if made:
        await db.commit()
    return made


async def tick() -> int:
    """Plan bots for every user who turned auto-join on. One user's calendar failing doesn't stop the others."""
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import User

    if bot.provider() is None:
        return 0
    async with SessionLocal() as db:
        ids = (await db.execute(select(User.id).where(User.meeting_prefs["bot_auto_join"].astext == "true"))).scalars().all()
    made = 0
    for uid in ids:
        try:
            async with SessionLocal() as db:
                user = await db.get(User, uid)
                if user is not None and user.suspended_at is None:
                    made += await plan_for(db, user)
        except Exception:  # noqa: BLE001
            log.warning("meeting auto-join failed for a user", exc_info=True)
    return made
