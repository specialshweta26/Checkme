"""/api/meetings (docs/MEETINGS.md): the meeting assistant. The page records clips and uploads them here; each clip is
transcribed and appended. Audio is never stored."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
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
    return {"enabled": voice.enabled()}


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
    for e in events:
        e["meeting_id"] = prepared.get(str(e.get("event_id")))
    return {"events": events, "calendar_connected": connected, "sources": sources}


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
    m.notes = notes
    await db.commit()
    return service.serialize(m)
