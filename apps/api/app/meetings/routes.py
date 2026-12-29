"""/api/meetings (docs/MEETINGS.md): the meeting assistant. The page records clips and uploads them here; each clip is
transcribed and appended. Audio is never stored."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import rate_limited
from app.db import get_db
from app.deps import current_user
from app.meetings import service
from app.models import Meeting, User
from app.voice import transcribe as voice

log = logging.getLogger(__name__)
router = APIRouter(prefix="/meetings", tags=["meetings"])

MAX_CLIP_BYTES = 6 * 1024 * 1024
SOURCES = {"mic", "tab", "desktop"}


class StartIn(BaseModel):
    title: str = Field(default="", max_length=300)
    source: str = "mic"
    consent: bool = False
    meeting_id: str | None = None  # start a meeting prepared from the calendar


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=600)


class RenameIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)


class PrepareIn(BaseModel):
    event: dict


class BotIn(BaseModel):
    join_url: str = Field(min_length=8, max_length=1000)
    title: str = Field(default="", max_length=300)
    consent: bool = False
    meeting_id: str | None = None  # a meeting prepared from the calendar
    at: str | None = None  # the meeting's start (ISO): a later meeting gets the bot when it starts
    end_at: str = Field(default="", max_length=60)  # when the calendar says it ends: the bot leaves a quiet call after that
    event_key: str = Field(default="", max_length=300)  # the calendar meeting (auto-join then leaves it to this bot)


class AutoJoinIn(BaseModel):
    on: bool
    consent: bool = False


class SkipIn(BaseModel):
    key: str = Field(min_length=1, max_length=300)
    skip: bool = True


async def _remember_skip(db: AsyncSession, user: User, key: str, skip: bool = True) -> None:
    """Auto-join never sends a bot to this calendar meeting (or, with skip False, may again)."""
    from app.meetings import autojoin

    u = await db.get(User, user.id)
    if u is not None and key:
        u.meeting_prefs = autojoin.with_skip(u, key, skip)


def _signin_open(signin: dict) -> bool:
    """A sign-in browser lives SIGNIN_SECONDS; after that its sandbox is gone and the sign-in must start again."""
    from datetime import datetime, timezone

    from app.meetings import bot

    if not signin.get("handle"):
        return False
    try:
        at = datetime.fromisoformat(str(signin.get("at")))
    except ValueError:
        return True
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - at).total_seconds() < bot.SIGNIN_SECONDS - 30


FAILED = ("failed", "needs_signin")  # a bot that didn't make it in: the upcoming list says so and offers a retry


def _google(user: User) -> dict:
    p = dict(user.meeting_prefs or {})
    return {"signed_in": bool(p.get("bot_google")), "at": p.get("bot_google_at"),
            "account": str(p.get("bot_google_account") or ""), "needs_signin": bool(p.get("bot_google") and p.get("bot_google_out")),
            "signing_in": _signin_open(p.get("bot_signin") or {})}  # fmt: skip


async def _save_fresh_google(db: AsyncSession, user_id, state: dict) -> None:
    """A bot sent back the bot account's rotated sign-in cookies: keep them (encrypted), so the sign-in lasts."""
    import json

    from app.meetings import bot, meetbot
    from app.security import encrypt

    state = meetbot.google_cookies(state)
    raw = json.dumps(state)
    if not meetbot.signed_in(state) or len(raw) > 200_000:
        return
    u = await db.get(User, user_id)
    if u is None or not (u.meeting_prefs or {}).get("bot_google"):
        return  # the user removed the sign-in meanwhile
    prefs = {k: v for k, v in (u.meeting_prefs or {}).items() if k != "bot_google_out"}
    u.meeting_prefs = {**prefs, "bot_google": encrypt(raw), "bot_google_fresh_at": bot.now_iso()}


async def _signed_out(db: AsyncSession, user_id, meeting_id) -> None:
    """Google signed the bot out: the page asks for a new sign-in, and the user gets a nudge (once a day)."""
    from datetime import datetime, timezone

    from app.meetings import bot
    from app.nudges import service as nudges

    u = await db.get(User, user_id)
    if u is None:
        return
    u.meeting_prefs = {**(u.meeting_prefs or {}), "bot_google_out": bot.now_iso()}
    day = datetime.now(timezone.utc).date().isoformat()
    await nudges.add(db, user_id, kind="task", key=f"meeting-bot-signin:{day}",
                     title="Lumio's meeting bot needs a new Google sign-in",
                     body="Google signed the bot's account out, so it can't join Meet calls. Sign it in again on the Meetings page.",
                     href="/meetings", action="Sign in", source={"meeting_id": str(meeting_id)})  # fmt: skip


class IngestIn(BaseModel):
    status: str = Field(default="", max_length=30)
    note: str = Field(default="", max_length=300)
    lines: list[dict] = Field(default_factory=list, max_length=50)
    google_state: dict | None = None  # the bot account's refreshed cookies (Meet bots signed in to Google)


async def _own(db: AsyncSession, user: User, meeting_id: str, lock: bool = False) -> Meeting:
    try:
        mid = uuid.UUID(str(meeting_id))
    except ValueError:
        raise HTTPException(404, "Meeting not found")
    q = select(Meeting).where(Meeting.id == mid, Meeting.user_id == user.id)
    if lock:
        q = q.with_for_update()
    m = (await db.execute(q)).scalar_one_or_none()
    if m is None:
        raise HTTPException(404, "Meeting not found")
    return m


async def _cap(db: AsyncSession, user: User) -> None:
    from app.agent import meter

    if await meter.over_user_cap(db, user):
        raise HTTPException(429, meter.CAP_MESSAGE)


@router.get("/status")
async def status(user: User = Depends(current_user)):
    from app.meetings import bot

    return {"enabled": voice.enabled(), "bot": bot.provider() is not None}


@router.get("")
async def list_meetings(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    rows = (
        await db.execute(select(Meeting).where(Meeting.user_id == user.id).order_by(Meeting.created_at.desc()).limit(60))
    ).scalars().all()
    return {"meetings": [service.serialize(m, full=False) for m in rows]}


@router.get("/upcoming")
async def upcoming(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    events, connected, sources = await service.upcoming(db, user)
    ids = [e.get("event_id") for e in events if e.get("event_id")]
    prepared: dict[str, str] = {}
    if ids:
        rows = (await db.execute(select(Meeting).where(Meeting.user_id == user.id, Meeting.status == "planned"))).scalars().all()
        prepared = {str((m.event or {}).get("event_id")): str(m.id) for m in rows if (m.event or {}).get("event_id")}
    from app.meetings import autojoin, bot

    # Each event's bot: a scheduled or live one, else the latest one that failed (so the page says it couldn't join and
    # offers to send it again instead of still promising "Bot will join").
    from datetime import datetime, timedelta, timezone

    since = datetime.now(timezone.utc) - timedelta(days=2)
    with_bot = (
        await db.execute(
            select(Meeting)
            .where(Meeting.user_id == user.id, Meeting.bot["state"].astext.in_(("scheduled", *bot.LIVE, *FAILED)),
                   Meeting.created_at >= since)
            .order_by(Meeting.created_at)
        )
    ).scalars().all()  # fmt: skip
    bots: dict[str, Meeting] = {}
    for m in with_bot:
        for k in {str((m.bot or {}).get("event_key") or ""), autojoin.event_key(m.event) if (m.event or {}).get("event_id") else ""} - {""}:
            if (m.bot or {}).get("state") in FAILED and bots.get(k) is not None and (bots[k].bot or {}).get("state") not in FAILED:
                continue  # a scheduled or live bot wins over an older failure
            bots[k] = m
    me = await db.get(User, user.id) or user
    skipped = set(autojoin.prefs(me).get("bot_skip") or [])
    for e in events:
        e["meeting_id"] = prepared.get(str(e.get("event_id")))
        key = e["key"] = autojoin.event_key(e)
        e["skipped"] = key in skipped
        m = bots.get(key)
        e["bot"] = bot.public(m.bot) if m else None
        e["bot_meeting_id"] = str(m.id) if m else None
    return {"events": events, "calendar_connected": connected, "sources": sources, "auto_join": autojoin.is_on(me)}


@router.get("/bot/auto")
async def auto_join_get(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    from app.meetings import autojoin

    return {"on": autojoin.is_on(await db.get(User, user.id) or user)}


@router.put("/bot/auto")
async def auto_join_set(body: AutoJoinIn, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    """Turn auto-join on (the bot joins every calendar meeting with a call link) or off."""
    from app.meetings import autojoin, bot

    if body.on and bot.provider() is None:
        raise HTTPException(503, "Meeting bots aren't set up on this server.")
    u = await db.get(User, user.id)
    try:
        u.meeting_prefs = autojoin.with_auto(u, body.on)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    await db.commit()
    return {"on": autojoin.is_on(u)}


@router.get("/bot/google")
async def bot_google(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    """Whether the bot has its own Google sign-in (Meet admits only signed-in guests to personal accounts' meetings)."""
    return _google(await db.get(User, user.id) or user)


@router.post("/bot/google/start")
async def bot_google_start(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    """Open a browser at Google's sign-in in a short-lived sandbox; the page shows its screen for the user to sign in."""
    import secrets

    from app.meetings import bot

    p = bot.provider()
    if p is None or not hasattr(p, "signin_start"):
        raise HTTPException(503, "Meeting bots aren't set up on this server.")
    await _cap(db, user)
    if await rate_limited(f"meet-bot-signin:{user.id}", 3):
        raise HTTPException(429, "Wait a minute before trying again.")
    u = await db.get(User, user.id)
    old = (u.meeting_prefs or {}).get("bot_signin") or {}
    if old.get("handle"):
        await p.stop(old["handle"])
    try:
        out = await p.signin_start(secrets.token_urlsafe(18))
    except Exception as exc:  # noqa: BLE001
        log.warning("bot google sign-in start failed: %s", type(exc).__name__)
        raise HTTPException(502, bot.start_error(exc))
    u.meeting_prefs = {**(u.meeting_prefs or {}), "bot_signin": {"handle": out["handle"], "at": bot.now_iso()}}
    await db.commit()
    return {"control_url": out.get("control_url", ""), **_google(u)}


@router.post("/bot/google/finish")
async def bot_google_finish(auto: bool = False, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    """Read the Google sign-in out of the sign-in browser, save it encrypted, and remove the sandbox. With ``auto`` (the
    page asks every few seconds) it first checks quietly, and saves as soon as the user has signed in."""
    import json

    from app.meetings import bot, meetbot
    from app.security import encrypt

    p = bot.provider()
    u = await db.get(User, user.id)
    signin = (u.meeting_prefs or {}).get("bot_signin") or {}
    handle = signin.get("handle")
    if p is None or not handle:
        raise HTTPException(409, "Start the sign-in first.")
    if not _signin_open(signin):
        u.meeting_prefs = {k: v for k, v in (u.meeting_prefs or {}).items() if k != "bot_signin"}
        await db.commit()
        raise HTTPException(409, "The sign-in browser closes after 30 minutes. Start the sign-in again and press Done when signed in.")
    if auto:
        try:
            ready = await p.signin_check(handle) if hasattr(p, "signin_check") else False
        except Exception as exc:  # noqa: BLE001
            log.warning("bot google sign-in check failed: %s", type(exc).__name__)
            ready = False
        if not ready:
            return {**_google(u), "waiting": True}
    try:
        state = json.loads(await p.signin_read(handle) or "{}")
    except Exception as exc:  # noqa: BLE001
        log.warning("bot google sign-in read failed: %s", type(exc).__name__)
        raise HTTPException(502, "Couldn't read the sign-in. Try again, or start over.")
    account = str(state.get("account") or "")[:200]
    state = meetbot.google_cookies(state)
    if not meetbot.signed_in(state):
        raise HTTPException(409, "The bot's browser isn't signed in to Google yet. Finish signing in, then press Done.")
    await p.stop(handle)
    prefs = {k: v for k, v in (u.meeting_prefs or {}).items() if k not in ("bot_signin", "bot_google_out")}
    u.meeting_prefs = {**prefs, "bot_google": encrypt(json.dumps(state)), "bot_google_at": bot.now_iso(),
                       "bot_google_account": account}  # fmt: skip
    await db.commit()
    return _google(u)


class TypeIn(BaseModel):
    text: str = Field("", max_length=500)
    enter: bool = False


@router.post("/bot/google/type")
async def bot_google_type(body: TypeIn, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    """Type text into the sign-in browser exactly as written (the live screen can drop capitals and symbols).
    The text is passed straight through: never stored or logged."""
    from app.meetings import bot

    p = bot.provider()
    u = await db.get(User, user.id)
    signin = (u.meeting_prefs or {}).get("bot_signin") or {}
    handle = signin.get("handle") if _signin_open(signin) else ""
    if p is None or not handle or not hasattr(p, "signin_type"):
        raise HTTPException(409, "Start the sign-in first.")
    if not body.text and not body.enter:
        raise HTTPException(422, "Nothing to type.")
    if await rate_limited(f"meet-bot-type:{user.id}", 30):
        raise HTTPException(429, "Wait a minute before trying again.")
    try:
        await p.signin_type(handle, body.text, body.enter)
    except Exception as exc:  # noqa: BLE001
        log.warning("bot google sign-in typing failed: %s", type(exc).__name__)
        raise HTTPException(502, "Couldn't type into the sign-in browser. Try again, or start over.")
    return {"ok": True}


@router.post("/bot/google/cancel")
async def bot_google_cancel(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    from app.meetings import bot

    u = await db.get(User, user.id)
    handle = ((u.meeting_prefs or {}).get("bot_signin") or {}).get("handle")
    p = bot.provider()
    if handle and p is not None:
        await p.stop(handle)
    u.meeting_prefs = {k: v for k, v in (u.meeting_prefs or {}).items() if k != "bot_signin"}
    await db.commit()
    return _google(u)


@router.delete("/bot/google")
async def bot_google_forget(db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    """Forget the bot's Google sign-in."""
    u = await db.get(User, user.id)
    drop = ("bot_google", "bot_google_at", "bot_google_account", "bot_google_out", "bot_google_fresh_at")
    u.meeting_prefs = {k: v for k, v in (u.meeting_prefs or {}).items() if k not in drop}
    await db.commit()
    return _google(u)


@router.post("/bot/skip")
async def auto_join_skip(body: SkipIn, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    """Auto-join leaves this calendar meeting out (or, with skip false, includes it again)."""
    await _remember_skip(db, user, body.key, body.skip)
    await db.commit()
    return {"ok": True, "key": body.key, "skipped": body.skip}


@router.post("/prepare")
async def prepare(body: PrepareIn, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    await _cap(db, user)
    if await rate_limited(f"meet-brief:{user.id}", 10):
        raise HTTPException(429, "Too many briefs at once. Wait a minute.")
    keep = ("event_id", "title", "start", "end", "timezone", "location", "organizer", "attendees", "description", "connector_id", "join_url")
    event = {k: body.event.get(k) for k in keep if body.event.get(k) not in (None, "", [])}
    if isinstance(event.get("attendees"), list):
        event["attendees"] = [str(a)[:200] for a in event["attendees"][:15]]
    for k in ("title", "start", "end", "timezone", "location", "organizer", "event_id", "connector_id", "join_url"):
        if k in event:
            event[k] = str(event[k])[:300]
    if "description" in event:
        event["description"] = str(event["description"])[:2000]
    if not event.get("title"):
        raise HTTPException(400, "Pick a calendar event to prepare for.")
    # Get the description too: list_events leaves it out.
    if event.get("connector_id") and event.get("event_id") and "description" not in event:
        try:
            from app.inbox.service import connector_for

            rt = await connector_for(db, user, uuid.UUID(event["connector_id"]))
            if rt is not None:
                full = await rt.call("get_event", {"event_id": event["event_id"]})
                if isinstance(full, dict) and full.get("description"):
                    event["description"] = str(full["description"])[:2000]
        except Exception as exc:  # noqa: BLE001
            log.info("event detail skipped: %s", type(exc).__name__)
    try:
        brief = await service.make_brief(db, user, event)
    except Exception as exc:  # noqa: BLE001
        log.warning("meeting brief failed: %s", type(exc).__name__)
        raise HTTPException(502, "Couldn't prepare the brief. Try again.")
    existing = None
    if event.get("event_id"):
        rows = (await db.execute(select(Meeting).where(Meeting.user_id == user.id, Meeting.status == "planned"))).scalars().all()
        existing = next((m for m in rows if (m.event or {}).get("event_id") == event["event_id"]), None)
    m = existing or Meeting(user_id=user.id, status="planned", source="mic")
    m.title = event["title"][:300]
    m.event = event
    m.brief = brief
    if existing is None:
        db.add(m)
    await db.commit()
    await db.refresh(m)
    return service.serialize(m)


@router.post("")
async def start(body: StartIn, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    if not body.consent:
        raise HTTPException(400, "Confirm that everyone in the meeting knows it's being recorded.")
    if not voice.enabled():
        raise HTTPException(503, "Transcription isn't set up on this server.")
    await _cap(db, user)
    source = body.source if body.source in SOURCES else "mic"
    if body.meeting_id:
        m = await _own(db, user, body.meeting_id)
        if m.status == "done":
            raise HTTPException(409, "That meeting has ended. Start a new one.")
    else:
        m = Meeting(user_id=user.id)
        db.add(m)
    m.title = (body.title or m.title or "").strip()[:300] or f"Meeting {datetime.now(timezone.utc):%b %d, %H:%M} UTC"
    m.source = source
    m.status = "recording"
    m.started_at = m.started_at or datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(m)
    return service.serialize(m)


# ---- the meeting bot (app/meetings/bot.py) ---------------------------------------------------------------------------


def _when(at: str | None) -> datetime | None:
    if not at:
        return None
    try:
        when = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, "The meeting's start time isn't a date.")
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


@router.post("/bot")
async def send_bot(body: BotIn, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    """Send Lumio's bot to a call now, or when a calendar meeting starts."""
    from app.meetings import bot

    if bot.provider() is None:
        raise HTTPException(503, "Meeting bots aren't set up on this server.")
    try:
        url, platform = bot.clean_join_url(body.join_url)
    except bot.BotError as exc:
        raise HTTPException(400, str(exc))
    await _cap(db, user)
    if await rate_limited(f"meet-bot:{user.id}", 5):
        raise HTTPException(429, "Too many bots at once. Wait a minute.")
    live = (await db.execute(select(Meeting).where(Meeting.user_id == user.id, Meeting.bot["state"].astext.in_(bot.LIVE)))).scalars().all()
    if len(live) >= 2:
        raise HTTPException(409, "Two bots are already in calls. Stop one first.")
    when = _when(body.at)
    later = when is not None and (when - datetime.now(timezone.utc)).total_seconds() > 120
    if body.meeting_id:
        m = await _own(db, user, body.meeting_id)
        if m.status == "done":
            raise HTTPException(409, "That meeting has ended.")
        if (m.bot or {}).get("state") in (*bot.LIVE, "scheduled"):
            raise HTTPException(409, "A bot is already on its way to this meeting.")
    else:
        m = Meeting(user_id=user.id, status="planned")
        db.add(m)
    m.title = (body.title or m.title or "").strip()[:300] or f"{bot.PLATFORM_NAMES[platform]} call"
    m.source = "bot"
    m.bot = {"state": "scheduled" if later else "starting", "platform": platform, "join_url": url,
             "at": when.isoformat() if when else None, "note": "", "started_at": None if later else bot.now_iso(), "end_at": body.end_at or (m.event or {}).get("end_iso") or ""}  # fmt: skip
    if body.event_key:
        m.bot["event_key"] = body.event_key
    if not later:
        m.status = "recording"
        m.started_at = m.started_at or datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(m)
    if not later:
        bot.launch_later(m.id)
    return service.serialize(m)


async def _finish_bot(meeting_id) -> None:
    """After the bot leaves: close its sandbox, count its minutes, write the notes."""
    from app.db import SessionLocal
    from app.meetings import bot

    async with SessionLocal() as db:
        m = (await db.execute(select(Meeting).where(Meeting.id == meeting_id))).scalar_one_or_none()
        if m is None:
            return
        state = dict(m.bot or {})
        await bot.stop_handle(state)
        minutes = bot.meter_minutes(m.user_id, state)
        notes = None
        if m.transcript and m.status != "done":
            try:
                notes = await service.write_notes(m)
            except Exception as exc:  # noqa: BLE001
                log.warning("meeting notes failed: %s", type(exc).__name__)
        m = (await db.execute(select(Meeting).where(Meeting.id == meeting_id).with_for_update())).scalar_one_or_none()
        if m is None:
            return
        if m.bot:
            m.bot = {**m.bot, "minutes": minutes, "handle": ""}
        if m.status != "done":
            m.status = "done"
            m.ended_at = m.ended_at or datetime.now(timezone.utc)
            if notes is not None:
                m.notes = notes
        await db.commit()
        if notes is not None:
            await service.remember_meeting(db, m)  # into the user's memory, for later briefs and questions


def finish_later(meeting_id) -> None:
    import asyncio

    from app.meetings import bot

    task = asyncio.create_task(_finish_bot(meeting_id), name=f"meeting-bot-finish-{meeting_id}")
    bot._tasks.add(task)
    task.add_done_callback(bot._tasks.discard)


@router.post("/{meeting_id}/bot/stop")
async def stop_bot(meeting_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    from app.meetings import bot

    m = await _own(db, user, meeting_id, lock=True)
    state = (m.bot or {}).get("state")
    if not state or state in bot.FINAL:
        raise HTTPException(409, "No bot is in this meeting.")
    if state == "scheduled":
        key = str(m.bot.get("event_key") or "")
        if key:
            await _remember_skip(db, user, key)  # auto-join must not send it again
        m.bot, m.source = {}, "mic"  # cancelled before it left: back to a plain prepared meeting
    else:
        m.bot = {**m.bot, "state": "stopped", "note": "stopped by you", "ended_at": bot.now_iso()}
    await db.commit()
    await db.refresh(m)
    if state != "scheduled":
        finish_later(m.id)
    return service.serialize(m)


@router.post("/bot/ingest")
async def bot_ingest(body: IngestIn, db: AsyncSession = Depends(get_db), authorization: str = Header(default="")):
    """Called by the bot itself (no user session): what it heard and what it's doing. ``stop`` tells it to leave."""
    from app.meetings import bot

    mid = bot.read_token(authorization.removeprefix("Bearer ").strip())
    try:
        meeting_uuid = uuid.UUID(mid)
    except ValueError:
        raise HTTPException(401, "Bad bot token")
    m = (await db.execute(select(Meeting).where(Meeting.id == meeting_uuid).with_for_update())).scalar_one_or_none()
    if m is None:
        raise HTTPException(404, "Meeting not found")
    before = dict(m.bot or {})
    if before.get("state") in bot.FINAL:
        await db.commit()
        return {"stop": True}
    added: list[dict] = []
    if body.lines and float(m.seconds or 0) < service.MAX_SECONDS:
        m.transcript, added = bot.add_lines(m.transcript or [], body.lines)
        if added:
            m.seconds = max(float(m.seconds or 0), max(a["at"] for a in added))
    after = {**await bot.keep_alive(bot.advance(before, body.status, body.note)), "seen_at": bot.now_iso()}
    m.bot = after
    if body.google_state and before.get("platform") == "meet":
        await _save_fresh_google(db, m.user_id, body.google_state)
    if after.get("state") == "needs_signin" and before.get("state") != "needs_signin":
        await _signed_out(db, m.user_id, m.id)
    if m.status == "planned" and after.get("state") in bot.LIVE:
        m.status = "recording"
    await db.commit()
    user_id = m.user_id
    for seg in added:
        q = service.wake_question(seg["said"])
        if not q:
            continue
        user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        m = (await db.execute(select(Meeting).where(Meeting.id == meeting_uuid))).scalar_one()
        if user is None or service.already_asked(m.questions or [], q):
            continue
        from app.agent import meter

        if await meter.over_user_cap(db, user):
            continue
        reply = await service.answer(db, user, m, q)
        m = (await db.execute(select(Meeting).where(Meeting.id == meeting_uuid).with_for_update())).scalar_one()
        m.questions = [*(m.questions or []), {"q": q, "a": reply, "at": seg["at"], "spoken": True}]
        await db.commit()
    if after.get("state") in bot.FINAL:
        finish_later(meeting_uuid)
        return {"stop": True}
    return {"stop": False}


@router.get("/{meeting_id}")
async def get_meeting(meeting_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    return service.serialize(await _own(db, user, meeting_id))


@router.patch("/{meeting_id}")
async def rename(meeting_id: str, body: RenameIn, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    m = await _own(db, user, meeting_id)
    m.title = body.title.strip()[:300]
    await db.commit()
    return service.serialize(m, full=False)


@router.delete("/{meeting_id}")
async def delete(meeting_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    m = await _own(db, user, meeting_id)
    if (m.bot or {}).get("handle"):
        from app.meetings import bot

        await bot.stop_handle(m.bot)
    if (m.bot or {}).get("event_key"):
        await _remember_skip(db, user, str(m.bot["event_key"]))  # a deleted meeting isn't joined again
    await db.delete(m)
    await db.commit()
    return {"ok": True}


@router.post("/{meeting_id}/audio")
async def audio(
    meeting_id: str,
    audio: UploadFile = File(...),
    seq: int = Form(...),
    at: float = Form(0),
    seconds: float = Form(0),
    language: str = Form(""),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(current_user),
):
    from app.agent import meter

    m = await _own(db, user, meeting_id)
    if m.status != "recording":
        raise HTTPException(409, "This meeting isn't recording.")
    if seq < 0 or seq >= service.MAX_CLIPS or float(m.seconds or 0) >= service.MAX_SECONDS:
        raise HTTPException(413, "This meeting has reached the four-hour limit. End it and start a new one.")
    if await rate_limited(f"meet-audio:{user.id}", 20):
        raise HTTPException(429, "Too many clips at once. Wait a moment.")
    await _cap(db, user)
    kind = (audio.content_type or "").split(";")[0].strip().lower()
    if voice.extension(kind) is None:
        raise HTTPException(415, "That recording format isn't supported.")
    data = await audio.read(MAX_CLIP_BYTES + 1)
    if len(data) > MAX_CLIP_BYTES:
        raise HTTPException(413, "That clip is too large.")
    clip_s = max(0.0, min(float(seconds or 0), 120.0))
    text = ""
    if len(data) >= 800:
        try:
            text = await voice.transcribe(data, kind, language=language, prompt=service.transcript_text(m.transcript or [], 800))
        except Exception as exc:  # noqa: BLE001
            log.warning("meeting clip transcription failed: %s", type(exc).__name__)
            raise HTTPException(502, "Couldn't transcribe that clip. It will be retried.")
        meter.count("transcribe:seconds", max(1.0, clip_s), user_id=user.id, feature="meetings")
    # Lock the row while appending, so two clips arriving together can't overwrite each other.
    m = await _own(db, user, meeting_id, lock=True)
    segment = None
    if text:
        m.transcript = service.add_segment(m.transcript or [], seq, at, text)
        segment = {"seq": seq, "at": round(float(at or 0), 1), "text": text}
    m.seconds = max(float(m.seconds or 0), float(at or 0) + clip_s)
    await db.commit()
    asked = None
    q = service.wake_question(text)
    if q and not service.already_asked(m.questions or [], q):
        reply = await service.answer(db, user, m, q)
        m = await _own(db, user, meeting_id, lock=True)
        asked = {"q": q, "a": reply, "at": round(float(at or 0), 1), "spoken": True}
        m.questions = [*(m.questions or []), asked]
        await db.commit()
    return {"segment": segment, "asked": asked, "seconds": round(float(m.seconds or 0))}


@router.post("/{meeting_id}/ask")
async def ask(meeting_id: str, body: AskIn, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    m = await _own(db, user, meeting_id)
    if await rate_limited(f"meet-ask:{user.id}", 12):
        raise HTTPException(429, "Too many questions at once. Wait a moment.")
    await _cap(db, user)
    reply = await service.answer(db, user, m, body.question)
    m = await _own(db, user, meeting_id, lock=True)
    item = {"q": body.question.strip(), "a": reply, "at": round(float(m.seconds or 0), 1), "spoken": False}
    m.questions = [*(m.questions or []), item]
    await db.commit()
    return item


@router.post("/{meeting_id}/end")
async def end(meeting_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    m = await _own(db, user, meeting_id)
    if m.status == "planned":
        raise HTTPException(409, "This meeting hasn't started.")
    from app.meetings import bot

    if (m.bot or {}).get("state") in bot.LIVE:
        # Ending a meeting the bot is in takes the bot out too.
        await bot.stop_handle(m.bot)
        m.bot = {**m.bot, "state": "stopped", "note": "stopped by you", "ended_at": bot.now_iso(), "handle": ""}
        m.bot = {**m.bot, "minutes": bot.meter_minutes(m.user_id, m.bot)}
        await db.commit()
        m = await _own(db, user, meeting_id)
    try:
        notes = await service.write_notes(m)
    except Exception as exc:  # noqa: BLE001
        log.warning("meeting notes failed: %s", type(exc).__name__)
        notes = None
    m = await _own(db, user, meeting_id, lock=True)
    m.status = "done"
    m.ended_at = m.ended_at or datetime.now(timezone.utc)
    if notes is not None:
        m.notes = notes
    await db.commit()
    if notes is not None:
        await service.remember_meeting(db, m)  # into the user's memory, for later briefs and questions
    await db.refresh(m)
    out = service.serialize(m)
    if notes is None:
        out["notes_error"] = "Couldn't write the notes. Use Rewrite notes to try again."
    return out


@router.post("/{meeting_id}/notes")
async def rewrite_notes(meeting_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(current_user)):
    m = await _own(db, user, meeting_id)
    if m.status != "done":
        raise HTTPException(409, "End the meeting first.")
    await _cap(db, user)
    try:
        notes = await service.write_notes(m)
    except Exception as exc:  # noqa: BLE001
        log.warning("meeting notes failed: %s", type(exc).__name__)
        raise HTTPException(502, "Couldn't write the notes. Try again.")
    m.notes = {**notes, **({"memory_id": m.notes["memory_id"]} if (m.notes or {}).get("memory_id") else {})}
    await db.commit()
    await service.remember_meeting(db, m)  # replaces the earlier memory of this meeting
    return service.serialize(m)
