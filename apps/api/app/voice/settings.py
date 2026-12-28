"""Who listens and who speaks for one user (docs/VOICE.md), kept in ``users.assistant_prefs["voice"]``.

A source is "device" (the browser's own voice, free), "lumio" (Lumio's key) or the id of one of the user's saved keys."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.model_keys import service as keys
from app.model_keys.providers import PROVIDERS
from app.security import decrypt
from app.voice import live, speech

DEFAULTS = {"mode": "turns", "listen": "lumio", "speak": "device", "voice": "", "live_key": "", "live_voice": live.VOICES[0][0], "speed": 1.0}


def lumio_listens() -> bool:
    s = get_settings()
    return bool(s.voice_input and s.openai_api_key)


def lumio_speaks() -> bool:
    s = get_settings()
    return bool(s.voice_output and s.openai_api_key)


async def options(db: AsyncSession, user) -> dict[str, Any]:
    """What this user can pick, and what is picked now: a removed key falls back to the default."""
    piece = {"lumio": speech.SERVICES["openai"].piece}
    listen, speak, live_keys = [], [{"id": "device", "name": "This device", "detail": "Free"}], []
    if lumio_listens():
        listen.append({"id": "lumio", "name": "Lumio", "detail": ""})
    if lumio_speaks():
        speak.append({"id": "lumio", "name": "Lumio", "detail": ""})
    for k in await keys._keys(db, user.id):
        service = speech.SERVICES.get(k.provider)
        if service is None or k.status != "ok":
            continue
        row = {"id": str(k.id), "name": PROVIDERS[k.provider].name, "detail": k.label if k.label != PROVIDERS[k.provider].name else "Your key"}
        if service.listen:
            listen.append(row)
        if service.speak:
            speak.append(row)
            piece[row["id"]] = service.piece
        if k.provider == "openai":
            live_keys.append(row)
    saved = {**DEFAULTS, **{k: v for k, v in ((user.assistant_prefs or {}).get("voice") or {}).items() if k in DEFAULTS}}
    if saved["listen"] not in {r["id"] for r in listen}:
        saved["listen"] = listen[0]["id"] if listen else ""
    if saved["speak"] not in {r["id"] for r in speak}:
        saved["speak"], saved["voice"] = "device", ""
    if saved["live_key"] not in {r["id"] for r in live_keys}:
        saved["live_key"] = live_keys[0]["id"] if live_keys else ""
    if saved["mode"] == "live" and not live_keys:
        saved["mode"] = "turns"
    return {"settings": saved, "listen": listen, "speak": speak, "live": live_keys, "piece": piece.get(saved["speak"], 600),
            "live_voices": [{"id": i, "name": n, "detail": d} for i, n, d in live.VOICES]}  # fmt: skip


async def save(db: AsyncSession, user, patch: dict[str, Any]) -> dict[str, Any]:
    now = await options(db, user)
    new = {**now["settings"], **{k: v for k, v in patch.items() if k in DEFAULTS and v is not None}}
    if new["mode"] not in ("turns", "live"):
        raise ValueError("Pick Turn by turn or Live.")
    if new["mode"] == "live" and not now["live"]:
        raise ValueError("Live conversation needs your own OpenAI key. Add one in Models and keys.")
    for field, rows in (("listen", now["listen"]), ("speak", now["speak"]), ("live_key", now["live"])):
        if new[field] and new[field] not in {r["id"] for r in rows}:
            raise ValueError("That voice service isn't available any more.")
    if new["speak"] != now["settings"]["speak"] and "voice" not in {k for k, v in patch.items() if v is not None}:
        new["voice"] = ""  # voices belong to one service
    new["voice"], new["live_voice"] = str(new["voice"])[:200], str(new["live_voice"])[:40]
    new["speed"] = max(0.7, min(1.5, float(new["speed"])))
    user.assistant_prefs = {**(user.assistant_prefs or {}), "voice": new}
    await db.commit()
    return await options(db, user)


async def source(db: AsyncSession, user, ident: str) -> tuple[str, str]:
    """(provider, key) for "lumio" or one of this user's saved keys. Raises ValueError."""
    if ident == "lumio":
        return "openai", get_settings().openai_api_key or ""
    try:
        row = await keys._key(db, user.id, ident)
    except keys.ModelKeyError as exc:
        raise ValueError("That key isn't saved any more. Pick another in voice settings.") from exc
    key = decrypt(row.key_enc)
    if row.provider not in speech.SERVICES or not key:
        raise ValueError("That key can't be used for voice. Pick another in voice settings.")
    return row.provider, key
