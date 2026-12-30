"""/api/nudges: the reminders Lumio sends by itself (docs/NUDGES.md)."""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import rate_limited
from app.db import get_db
from app.deps import current_user
from app.models import User
from app.nudges import service

router = APIRouter(prefix="/nudges", tags=["nudges"])


class SettingsPatch(BaseModel):
    on: bool | None = None
    kinds: dict[str, bool] | None = None
    quiet: bool | None = None
    quiet_start: str | None = None
    quiet_end: str | None = None
    desktop: bool | None = None
    channel: bool | None = None
    web: bool | None = None
    meeting_lead: int | None = None
    brief_lead: int | None = None


class SnoozeIn(BaseModel):
    until: str = "1h"  # 1h | 3h | tomorrow | an ISO time


class ReminderIn(BaseModel):
    text: str
    when: str | None = None  # ISO time; local to the user when it has no offset
    in_minutes: int | None = None


async def _extras(db: AsyncSession, user: User) -> dict:
    from app.channels.service import get_default
    from app.desktop.agent import is_online

    return {"default_channel": await get_default(db, user.id), "desktop_online": await is_online(user.id)}


@router.get("")
async def list_nudges(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    state = await service.get_state(db, user.id)
    await db.commit()
    return {
        **await service.listing(db, user.id),
        "settings": service.settings_of(state),
        "kinds": service.KIND_LABELS,
        "timezone": user.timezone or "Asia/Kolkata",
        **await _extras(db, user),
    }


class OpenChatIn(BaseModel):
    nudge_id: int | None = None
    conversation: str = ""


@router.post("/open-chat")
async def open_chat(body: OpenChatIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """The chat for a notification whose own chat was deleted: a new one that starts with what it said."""
    try:
        return {"session_id": await service.open_chat(db, user, nudge_id=body.nudge_id, conversation=body.conversation)}
    except (KeyError, ValueError) as exc:
        raise HTTPException(404, "Nudge not found.") from exc


@router.get("/{nudge_id}")
async def one(nudge_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """The notification the user just opened, so the page can say what it was about. Opening it counts as seen."""
    try:
        row = await service.get_own(db, user.id, nudge_id)
    except KeyError as exc:
        raise HTTPException(404, "Nudge not found.") from exc
    if row.status == "sent" and not row.seen:
        row.seen = True
        await db.commit()
    return {"nudge": service.serialize(row)}


@router.patch("/settings")
async def save_settings(body: SettingsPatch, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return {"settings": await service.save_settings(db, user.id, body.model_dump(exclude_none=True))}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/seen")
async def seen(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return {"marked": await service.mark_seen(db, user.id)}


@router.post("/{nudge_id}/snooze")
async def snooze(nudge_id: int, body: SnoozeIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return {"nudge": service.serialize(await service.snooze(db, user, nudge_id, body.until))}
    except KeyError as exc:
        raise HTTPException(404, "Nudge not found.") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/{nudge_id}/dismiss")
async def dismiss(nudge_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return {"nudge": service.serialize(await service.close(db, user, nudge_id, "dismissed"))}
    except KeyError as exc:
        raise HTTPException(404, "Nudge not found.") from exc


@router.post("/{nudge_id}/done")
async def done(nudge_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return {"nudge": service.serialize(await service.close(db, user, nudge_id, "done"))}
    except KeyError as exc:
        raise HTTPException(404, "Nudge not found.") from exc


def reminder_time(user: User, when: str | None, in_minutes: int | None, now: datetime) -> datetime:
    if in_minutes is not None:
        if not 1 <= int(in_minutes) <= 60 * 24 * 365:
            raise ValueError("Pick between 1 minute and a year.")
        return now + timedelta(minutes=int(in_minutes))
    if not when:
        raise ValueError("Say when: a time, or in how many minutes.")
    try:
        at = datetime.fromisoformat(str(when).strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Give the time like 2026-12-21T09:30.") from exc
    if at.tzinfo is None:
        at = at.replace(tzinfo=service.zone(user.timezone or ""))
    if at <= now - timedelta(minutes=1):
        raise ValueError("That time has passed.")
    return at


@router.post("/reminders")
async def add_reminder(body: ReminderIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    if await rate_limited(f"nudge-reminder:{user.id}", 30):
        raise HTTPException(429, "Too many reminders at once. Wait a minute.")
    try:
        at = reminder_time(user, body.when, body.in_minutes, service.now_utc())
        return {"nudge": service.serialize(await service.set_reminder(db, user, body.text, at))}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/check")
async def check_now(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Scan for this user now (calendar included) and send what is due."""
    from app.db import SessionLocal
    from app.nudges import engine

    if await rate_limited(f"nudge-check:{user.id}", 2):
        raise HTTPException(429, "Checked just now. Wait a minute.")
    return await engine.check_now(db, SessionLocal, user)


# ---------------------------------------------------------------- Web Push


class PushIn(BaseModel):
    endpoint: str
    p256dh: str = ""
    auth: str = ""
    mobile: bool = False


@router.get("/push/key")
async def push_key(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from app.nudges import webpush

    return {"key": (await webpush.keys(db))[0], "browsers": await webpush.count(db, user.id)}


@router.post("/push/subscribe")
async def push_subscribe(body: PushIn, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from app.nudges import webpush

    session_id = getattr(request.state, "auth_session_id", None)
    if session_id is None:
        raise HTTPException(400, "Sign in on this browser first.")
    try:
        await webpush.subscribe(db, user.id, session_id, body.endpoint, body.p256dh, body.auth, body.mobile)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"on": True}


@router.post("/push/unsubscribe")
async def push_unsubscribe(body: PushIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from app.nudges import webpush

    await webpush.unsubscribe(db, user.id, body.endpoint)
    return {"on": False}


@router.post("/push/test")
async def push_test(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from app.nudges import webpush

    if await rate_limited(f"push-test:{user.id}", 5):
        raise HTTPException(429, "Wait a minute before the next test.")
    result = await webpush.send_user(db, user.id, {
        "title": "Notifications are on", "body": "Lumio can now reach you here, even with no tab open.", "url": "/goals", "tag": "push-test"})  # fmt: skip
    return {"result": result}
