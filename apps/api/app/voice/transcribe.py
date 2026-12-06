"""Turn a recording into text with OpenAI's transcription model. Shared by voice input and the meeting assistant."""

from __future__ import annotations

from app.config import get_settings

TYPES = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "mp4", "audio/mpeg": "mp3", "audio/wav": "wav",
         "audio/x-wav": "wav", "audio/m4a": "m4a", "audio/x-m4a": "m4a", "audio/aac": "m4a",
         "video/webm": "webm", "video/mp4": "mp4"}  # fmt: skip


def enabled() -> bool:
    s = get_settings()
    return bool(getattr(s, "voice_input", True) and s.openai_api_key)


def extension(content_type: str | None) -> str | None:
    return TYPES.get((content_type or "").split(";")[0].strip().lower())


def language_hint(language: str) -> str:
    lang = language.strip().lower()[:5] if language and language.strip().isascii() else ""
    return lang.split("-")[0] if lang else ""


async def transcribe(data: bytes, content_type: str, *, language: str = "", prompt: str = "") -> str:
    """Raises on a provider error; the caller says what went wrong in its own words."""
    from app import llm_gateway

    kind = (content_type or "").split(";")[0].strip().lower()
    ext = TYPES.get(kind, "webm")
    lang = language_hint(language)
    extra: dict = {}
    if lang:
        extra["language"] = lang
    if prompt:
        extra["prompt"] = prompt[-800:]  # the words just before: keeps names and spelling steady across clips
    out = await llm_gateway.openai_client(llm_gateway.resolve(None, "transcribe")).audio.transcriptions.create(
        model=getattr(get_settings(), "transcribe_model", "") or "gpt-4o-mini-transcribe",
        file=(f"voice.{ext}", data, kind or "audio/webm"),
        **extra,
    )
    return (getattr(out, "text", "") or "").strip()
