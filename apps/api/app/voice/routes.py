"""Voice (docs/VOICE.md): recordings become text, answers become speech, and a live conversation gets its session.

The browser records (MediaRecorder: webm or mp4) and posts it here; the service the user picked turns it into text. The
audio isn't stored. On Lumio's own key a recording counts toward the user's usage and the daily cap applies; on the
user's own key their provider bills them.
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import rate_limited
from app.db import get_db
from app.deps import current_user
from app.models import User
from app.voice import live, speech
from app.voice import settings as voice_settings

log = logging.getLogger(__name__)
router = APIRouter(prefix="/voice", tags=["voice"])

MAX_BYTES = 8 * 1024 * 1024  # about 8 minutes of opus; the button stops at 2
TYPES = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "mp4", "audio/mpeg": "mp3", "audio/wav": "wav",
         "audio/x-wav": "wav", "audio/m4a": "m4a", "audio/x-m4a": "m4a", "video/webm": "webm"}  # fmt: skip


@router.get("/status")
async def status(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return {"enabled": bool((await voice_settings.options(db, user))["listen"])}


@router.get("/options")
async def options(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return await voice_settings.options(db, user)


class VoiceSettings(BaseModel):
    mode: str | None = None
    listen: str | None = None
    speak: str | None = None
    voice: str | None = None
    live_key: str | None = None
    live_voice: str | None = None
    speed: float | None = None


@router.put("/settings")
async def save_settings(body: VoiceSettings, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await voice_settings.save(db, user, body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


async def _speaker(db: AsyncSession, user: User, ident: str) -> tuple[str, str]:
    """The service and key that speak for this user; Lumio's only when the server offers it."""
    if ident == "device" or (ident == "lumio" and not voice_settings.lumio_speaks()):
        raise HTTPException(400, "Pick a voice service in voice settings.")
    try:
        return await voice_settings.source(db, user, ident)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/voices")
async def voices(speak: str, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    provider, key = await _speaker(db, user, speak)
    try:
        return {"voices": await speech.voices(provider, key)}
    except speech.SpeechError as exc:
        raise HTTPException(502, str(exc)) from exc


class SpeakIn(BaseModel):
    text: str = Field(min_length=1, max_length=speech.MAX_TEXT)
    speak: str = ""  # a source to try out; the saved one otherwise
    voice: str = ""


@router.post("/speak")
async def speak(body: SpeakIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """The answer, or one piece of it, as audio."""
    from app.agent import meter

    if await rate_limited(f"speak:{user.id}", 60):
        raise HTTPException(429, "Too much to say at once. Wait a minute.")
    saved = (await voice_settings.options(db, user))["settings"]
    ident = body.speak or saved["speak"]
    provider, key = await _speaker(db, user, ident)
    if ident == "lumio" and await meter.over_user_cap(db, user):
        raise HTTPException(429, meter.CAP_MESSAGE)
    try:
        voice = body.voice or (saved["voice"] if ident == saved["speak"] else "")
        if not voice:
            found = await speech.voices(provider, key)
            if not found:
                raise speech.SpeechError(f"This {speech.name_of(provider)} key has no voices yet.")
            voice = found[0]["id"]
        fixed = speech.SERVICES[provider].voices
        if fixed and voice not in fixed:
            voice = fixed[0]  # a voice the service no longer has
        if "/" in voice or ".." in voice:
            raise speech.SpeechError("Pick a voice from the list.")
        audio, kind = await speech.speak(provider, key, voice, body.text)
    except speech.SpeechError as exc:
        raise HTTPException(502, str(exc)) from exc
    if ident == "lumio":
        meter.count("speak:characters", len(body.text), user_id=user.id, feature="chat")
    return Response(audio, media_type=kind, headers={"Cache-Control": "no-store"})


class LiveIn(BaseModel):
    sdp: str = Field(min_length=20, max_length=60_000)
    agent_id: uuid.UUID
    session_id: uuid.UUID | None = None


@router.post("/live")
async def start_live(body: LiveIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Start a live conversation with one of the user's agents, on the user's own OpenAI key."""
    from sqlalchemy import select

    from app.models import ChatMessage, WorkspaceAgent

    if await rate_limited(f"live:{user.id}", 10):
        raise HTTPException(429, "Too many conversations started. Wait a minute.")
    agent = await db.get(WorkspaceAgent, body.agent_id)
    if agent is None or agent.user_id != user.id:
        raise HTTPException(404, "That agent isn't yours.")
    saved = (await voice_settings.options(db, user))["settings"]
    if not saved["live_key"]:
        raise HTTPException(400, "Live conversation needs your own OpenAI key. Add one in Models and keys.")
    said: list[tuple[str, str]] = []
    if body.session_id:
        rows = (await db.execute(
            select(ChatMessage.role, ChatMessage.content)
            .where(ChatMessage.user_id == user.id, ChatMessage.session_id == body.session_id, ChatMessage.role.in_(("user", "assistant")))
            .order_by(ChatMessage.id.desc()).limit(live.HISTORY)
        )).all()  # fmt: skip
        said = [(r, c or "") for r, c in reversed(rows)]
    who = f"the user's {agent.title}" if agent.title else "one of the user's assistants"
    try:
        _, key = await voice_settings.source(db, user, saved["live_key"])
        return {"sdp": await live.start(key, body.sdp, live.session(agent.name, who, saved["live_voice"], said))}
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/transcribe")
async def transcribe(audio: UploadFile = File(...), seconds: float = Form(0), language: str = Form(""),
                     user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):  # fmt: skip
    from app.agent import meter

    ident = (await voice_settings.options(db, user))["settings"]["listen"]
    if not ident:
        raise HTTPException(503, "Voice input isn't set up on this server.")
    if await rate_limited(f"voice:{user.id}", 20):
        raise HTTPException(429, "Too many recordings. Wait a minute.")
    if ident == "lumio" and await meter.over_user_cap(db, user):
        raise HTTPException(429, meter.CAP_MESSAGE)
    kind = (audio.content_type or "").split(";")[0].strip().lower()
    ext = TYPES.get(kind)
    if ext is None:
        raise HTTPException(415, "That recording format isn't supported.")
    data = await audio.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "That recording is too long. Keep it under two minutes.")
    if len(data) < 800:
        return {"text": ""}  # a click, not speech
    from app.voice.transcribe import transcribe as to_text

    try:
        if ident == "lumio":
            text = await to_text(data, kind, language=language)
        else:
            provider, key = await voice_settings.source(db, user, ident)
            return {"text": await speech.listen(provider, key, data, kind, language)}
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        log.warning("transcription failed: %s", type(exc).__name__)
        raise HTTPException(502, "Couldn't turn that into text. Try again.")
    meter.count("transcribe:seconds", max(1.0, min(float(seconds or 0), 600.0)), user_id=user.id, feature="chat")
    return {"text": text}
