"""Speech services for voice conversations (docs/VOICE.md): turning speech into text and text into speech.

A user picks who listens and who speaks: Lumio's own service, their device's voice (free, made in the browser), or a
service they saved a key for. Every call here takes the key it uses, so one user's key never serves another.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import get_settings
from app.model_keys.providers import PROVIDERS
from app.voice.transcribe import TYPES, language_hint

log = logging.getLogger(__name__)
TIMEOUT = 45.0
MAX_TEXT = 1500  # one request; the page sends a long answer in pieces
ELEVEN = "https://api.elevenlabs.io"
DEEPGRAM = "https://api.deepgram.com/v1"

OPENAI_VOICES = ("marin", "cedar", "alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer", "verse")
GROQ_VOICES = ("hannah", "autumn", "diana", "troy", "austin", "daniel")


@dataclass(frozen=True)
class Service:
    listen: str  # speech-to-text model, "" when it can't
    speak: str  # text-to-speech model, "" when it can't
    piece: int = 600  # the most characters to ask for at once
    voices: tuple[str, ...] = ()  # fixed voices; empty: the service is asked


SERVICES: dict[str, Service] = {
    "openai": Service("gpt-4o-mini-transcribe", "gpt-4o-mini-tts", voices=OPENAI_VOICES),
    "groq": Service("whisper-large-v3-turbo", "canopylabs/orpheus-v1-english", piece=190, voices=GROQ_VOICES),
    "elevenlabs": Service("scribe_v2", "eleven_flash_v2_5"),
    "deepgram": Service("nova-3", "aura-2"),
}


class SpeechError(ValueError):
    """The service refused or failed. The message is safe to show."""


def _failed(name: str, code: int) -> SpeechError:
    if code in (401, 403):
        return SpeechError(f"{name} didn't accept your key for this. Check the key and what it's allowed to do.")
    if code in (402, 429):
        return SpeechError(f"{name} says this key is out of quota or busy.")
    return SpeechError(f"{name} couldn't do that (error {code}). Try again, or pick another voice service.")


async def _send(name: str, method: str, url: str, **kw: Any) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as http:
            resp = await http.request(method, url, **kw)
    except httpx.HTTPError as exc:
        raise SpeechError(f"Lumio couldn't reach {name}. Try again.") from exc
    if resp.status_code >= 400:
        log.info("speech: %s answered %s", name, resp.status_code)
        raise _failed(name, resp.status_code)
    return resp


def _base(provider: str, key: str) -> str:
    """Lumio's own key goes where the server's OpenAI calls go (it may be a proxy); a user's key only to its provider."""
    own = get_settings().openai_api_key
    return (os.environ.get("OPENAI_BASE_URL", "").rstrip("/") if own and key == own else "") or PROVIDERS[provider].base_url


def name_of(provider: str) -> str:
    return PROVIDERS[provider].name


async def listen(provider: str, key: str, data: bytes, kind: str, language: str = "") -> str:
    name, model = name_of(provider), SERVICES[provider].listen
    ext, lang = TYPES.get(kind, "webm"), language_hint(language)
    if provider == "deepgram":
        resp = await _send(name, "POST", f"{DEEPGRAM}/listen", params={"model": model, "language": "multi", "smart_format": "true"},
                           headers={"Authorization": f"Token {key}", "Content-Type": kind or "audio/webm"}, content=data)  # fmt: skip
        try:
            return str(resp.json()["results"]["channels"][0]["alternatives"][0]["transcript"]).strip()
        except (KeyError, IndexError, TypeError, ValueError):
            return ""
    file = {"file": (f"voice.{ext}", data, kind or "audio/webm")}
    if provider == "elevenlabs":
        resp = await _send(name, "POST", f"{ELEVEN}/v1/speech-to-text", headers={"xi-api-key": key},
                           data={"model_id": model, "tag_audio_events": "false"}, files=file)  # fmt: skip
    else:
        resp = await _send(name, "POST", f"{_base(provider, key)}/audio/transcriptions", headers={"Authorization": f"Bearer {key}"},
                           data={"model": model, **({"language": lang} if lang else {})}, files=file)  # fmt: skip
    try:
        return str(resp.json().get("text") or "").strip()
    except ValueError:
        return ""


async def speak(provider: str, key: str, voice: str, text: str) -> tuple[bytes, str]:
    """The audio and its type. ``voice`` is an id from ``voices``."""
    name, service = name_of(provider), SERVICES[provider]
    text = text.strip()[:MAX_TEXT]
    if provider == "elevenlabs":
        resp = await _send(name, "POST", f"{ELEVEN}/v1/text-to-speech/{voice}", headers={"xi-api-key": key},
                           params={"output_format": "mp3_44100_64"}, json={"text": text, "model_id": service.speak})  # fmt: skip
    elif provider == "deepgram":
        resp = await _send(name, "POST", f"{DEEPGRAM}/speak", params={"model": voice, "encoding": "mp3"},
                           headers={"Authorization": f"Token {key}"}, json={"text": text})  # fmt: skip
    else:
        fmt = "wav" if provider == "groq" else "mp3"
        resp = await _send(name, "POST", f"{_base(provider, key)}/audio/speech", headers={"Authorization": f"Bearer {key}"},
                           json={"model": service.speak, "voice": voice, "input": text, "response_format": fmt})  # fmt: skip
        return resp.content, f"audio/{'wav' if fmt == 'wav' else 'mpeg'}"
    return resp.content, "audio/mpeg"


async def voices(provider: str, key: str) -> list[dict[str, str]]:
    """The voices this key can use: [{id, name, detail}]."""
    service, name = SERVICES[provider], name_of(provider)
    if service.voices:
        return [{"id": v, "name": v.capitalize(), "detail": ""} for v in service.voices]
    if provider == "elevenlabs":
        resp = await _send(name, "GET", f"{ELEVEN}/v2/voices", headers={"xi-api-key": key}, params={"page_size": 100})
        rows = resp.json().get("voices") or []
        return [{"id": str(v["voice_id"]), "name": str(v.get("name") or "Voice")[:80],
                 "detail": ", ".join(str(x) for x in ((v.get("labels") or {}).get(k) for k in ("accent", "gender")) if x)[:80]}
                for v in rows if v.get("voice_id")]  # fmt: skip
    resp = await _send(name, "GET", f"{DEEPGRAM}/models", headers={"Authorization": f"Token {key}"})
    out = []
    for v in resp.json().get("tts") or []:
        ident = str(v.get("canonical_name") or v.get("name") or "")
        if not ident.startswith(service.speak):
            continue
        langs = v.get("languages") or []
        out.append({"id": ident, "name": str(v.get("name") or ident).capitalize()[:80],
                    "detail": " · ".join(x for x in (str((v.get("metadata") or {}).get("accent") or ""), str(langs[0]) if langs else "") if x)[:80]})
    return out
