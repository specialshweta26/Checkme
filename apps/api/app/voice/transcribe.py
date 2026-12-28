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


OLDER = "gpt-4o-mini-transcribe"  # until 26 February 2027, for a key or proxy that doesn't have the new model yet


def models(first: str = "") -> list[str]:
    return list(dict.fromkeys([first or "gpt-transcribe", "gpt-transcribe", OLDER]))


def hints(model: str, lang: str) -> dict:
    """The language field this model takes."""
    return {} if not lang else {"languages": [lang]} if model.startswith("gpt-transcribe") else {"language": lang}


async def transcribe(data: bytes, content_type: str, *, language: str = "", prompt: str = "") -> str:
    """Raises on a provider error; the caller says what went wrong in its own words."""
    import openai

    from app import llm_gateway

    kind = (content_type or "").split(";")[0].strip().lower()
    ext = TYPES.get(kind, "webm")
    lang = language_hint(language)
    client = llm_gateway.openai_client(llm_gateway.resolve(None, "transcribe"))
    tries = models(getattr(get_settings(), "transcribe_model", ""))
    for n, model in enumerate(tries):
        extra: dict = {"extra_body": hints(model, lang)} if lang else {}
        if prompt:
            extra["prompt"] = prompt[-800:]  # the words just before: keeps names and spelling steady across clips
        try:
            out = await client.audio.transcriptions.create(model=model, file=(f"voice.{ext}", data, kind or "audio/webm"), **extra)
            return (getattr(out, "text", "") or "").strip()
        except (openai.BadRequestError, openai.NotFoundError, openai.PermissionDeniedError):
            if n + 1 == len(tries):
                raise
    return ""
