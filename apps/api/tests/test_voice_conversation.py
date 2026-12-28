"""Voice conversations (docs/VOICE.md): each user's own services and voices, keys that never leave the server, and
answers written to be heard."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app.config import get_settings
from app.deps import current_user
from app.model_keys import providers
from app.security import encrypt
from app.voice import live, routes, speech
from app.voice import settings as voice_settings


class Db:
    async def commit(self):
        pass


def _key(provider, secret):
    return SimpleNamespace(id=uuid.uuid4(), provider=provider, status="ok", label="", key_enc=encrypt(secret))


@pytest.fixture
def world(monkeypatch):
    """Two users with their own keys, and the voice services' answers."""
    asked: list[httpx.Request] = []

    def answer(req: httpx.Request) -> httpx.Response:
        asked.append(req)
        path = req.url.path
        if path == "/v2/voices":
            return httpx.Response(200, json={"voices": [{"voice_id": "v1", "name": "Asha", "labels": {"accent": "Indian", "gender": "female"}}]})
        if path == "/v1/models" and "deepgram" in req.url.host:
            return httpx.Response(200, json={"tts": [{"name": "luna", "canonical_name": "aura-2-luna-en", "languages": ["en"]}, {"name": "old", "canonical_name": "aura-old"}]})
        if path == "/v1/models" and "openai" in req.url.host:
            return httpx.Response(200, json={"data": [{"id": "gpt-4o-mini-tts"}, {"id": "gpt-realtime-2.1-mini"}]})
        if path == "/v1/tts/voices":
            return httpx.Response(200, json={"voices": [{"voice_id": "eve", "name": "Eve"}]})
        if path == "/v1/stt":
            return httpx.Response(200, json={"text": "hello there"})
        if path == "/v1/listen":
            return httpx.Response(200, json={"results": {"channels": [{"alternatives": [{"transcript": "hello there"}]}]}})
        if path.endswith(("speech-to-text", "transcriptions")):
            return httpx.Response(200, json={"text": " hello there "})
        if path == "/v1/live/sessions":
            return httpx.Response(201, json={"session": {"id": "s"}, "transport": {"type": "webrtc", "sdp": "v=0 answer"}})
        if req.headers.get("authorization") == "Bearer bad":
            return httpx.Response(401, json={"error": {"message": "secret detail bad"}})
        return httpx.Response(200, content=b"AUDIO")

    real = httpx.AsyncClient
    monkeypatch.setattr(speech.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    keys = {}

    async def of_user(db, user_id):
        return keys.get(user_id, [])

    async def one(db, user_id, ident):
        from app.model_keys.service import ModelKeyError

        for k in keys.get(user_id, []):
            if str(k.id) == ident:
                return k
        raise ModelKeyError("no")

    async def free(*a, **k):
        return False

    monkeypatch.setattr("app.model_keys.service._keys", of_user)
    monkeypatch.setattr("app.model_keys.service._key", one)
    monkeypatch.setattr(routes, "rate_limited", free)
    monkeypatch.setattr(get_settings(), "openai_api_key", "sk-lumio")

    def client(*rows):
        user = SimpleNamespace(id=uuid.uuid4(), email="u@example.com", assistant_prefs={"style": "brief"})
        keys[user.id] = list(rows)
        app = FastAPI()
        app.include_router(routes.router, prefix="/api")
        app.dependency_overrides[current_user] = lambda: user
        from app.db import get_db

        app.dependency_overrides[get_db] = Db
        c = real(transport=httpx.ASGITransport(app=app), base_url="http://test")
        c.user = user
        return c

    return SimpleNamespace(client=client, asked=asked)


async def test_without_keys_lumio_listens_and_the_device_speaks(world):
    c = world.client()
    o = (await c.get("/api/voice/options")).json()
    assert o["settings"]["listen"] == "lumio" and o["settings"]["speak"] == "device" and o["settings"]["mode"] == "turns"
    assert [s["id"] for s in o["speak"]] == ["device"] and o["live"] == []
    assert (await c.put("/api/voice/settings", json={"mode": "live"})).status_code == 400
    assert (await c.post("/api/voice/speak", json={"text": "hi", "speak": "lumio"})).status_code == 400  # Lumio's key isn't offered


async def test_each_user_speaks_with_their_own_key_only(world):
    mine, theirs = _key("elevenlabs", "el-mine"), _key("deepgram", "dg-theirs")
    a, b = world.client(mine), world.client(theirs)
    assert (await b.put("/api/voice/settings", json={"speak": str(mine.id)})).status_code == 400
    assert (await b.post("/api/voice/speak", json={"text": "hi", "speak": str(mine.id)})).status_code == 400
    assert not world.asked
    assert (await a.get(f"/api/voice/voices?speak={mine.id}")).json()["voices"] == [{"id": "v1", "name": "Asha", "detail": "Indian, female"}]
    saved = (await a.put("/api/voice/settings", json={"speak": str(mine.id), "voice": "v1", "listen": str(mine.id)})).json()
    assert saved["settings"]["voice"] == "v1" and a.user.assistant_prefs["style"] == "brief" and "el-mine" not in json.dumps(saved)
    r = await a.post("/api/voice/speak", json={"text": "Good morning"})
    assert r.content == b"AUDIO" and world.asked[-1].headers["xi-api-key"] == "el-mine" and "/v1/text-to-speech/v1" in str(world.asked[-1].url)
    r = await a.post("/api/voice/transcribe", files={"audio": ("voice", b"x" * 5000, "audio/webm")})
    assert r.json() == {"text": "hello there"} and world.asked[-1].headers["xi-api-key"] == "el-mine"
    # Another service has other voices: the old pick doesn't carry over.
    assert (await a.put("/api/voice/settings", json={"speak": "device"})).json()["settings"]["voice"] == ""


@pytest.mark.parametrize("provider,auth", [("deepgram", "Token k"), ("groq", "Bearer k"), ("openai", "Bearer k"), ("xai", "Bearer k")])
async def test_every_service_listens_and_speaks(world, provider, auth):
    assert await speech.listen(provider, "k", b"x" * 900, "audio/webm", "en-IN") == "hello there"
    assert world.asked[-1].headers["authorization"] == auth
    [first, *_] = await speech.voices(provider, "k")
    audio, kind = await speech.speak(provider, "k", first["id"], "Hello")
    assert audio == b"AUDIO" and kind.startswith("audio/") and world.asked[-1].headers["authorization"] == auth


async def test_a_refused_key_is_explained_without_the_services_own_text(world):
    c = world.client(k := _key("groq", "bad"))
    r = await c.post("/api/voice/speak", json={"text": "hi", "speak": str(k.id)})
    assert r.status_code == 502 and "didn't accept your key" in r.json()["detail"] and "secret" not in r.text


async def test_live_hands_the_work_to_the_agent():
    config = live.session("Mira", "the user's tutor", "nope", [("user", "Hi"), ("assistant", "Hello"), ("user", "  ")])
    assert config["delegation"] == {"type": "client"} and config["audio"]["output"]["voice"] == "marin"
    assert [m["content"][0]["type"] for m in config["input"]] == ["input_text", "output_text"] and "Mira" in config["instructions"]


async def test_live_sends_the_offer_with_the_users_key(world):
    assert await live.start("sk-user", "v=0 offer", {"model": "m"}) == "v=0 answer"
    req = world.asked[-1]
    assert req.headers["authorization"] == "Bearer sk-user" and json.loads(req.content)["transport"] == {"type": "webrtc", "sdp": "v=0 offer"}


async def test_voice_keys_are_checked_when_saved():
    def answer(req):
        ok = req.headers.get("xi-api-key") == "good" or req.headers.get("authorization") == "Token good"
        if not ok:
            return httpx.Response(401)
        return httpx.Response(200, json=[{"model_id": "eleven_flash_v2_5", "can_do_text_to_speech": True}, {"model_id": "x"}] if "eleven" in req.url.host else {"projects": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        assert await providers.check("elevenlabs", "good", client=http) == ["eleven_flash_v2_5"]
        assert await providers.check("deepgram", "good", client=http)
        for p in ("elevenlabs", "deepgram"):
            with pytest.raises(providers.KeyCheckFailed):
                await providers.check(p, "wrong", client=http)


def test_spoken_turns_get_spoken_answers():
    from app.agent.deep import system_prompt
    from app.voice.spoken import RULES

    user = SimpleNamespace(email="u@example.com", display_name="Asha", timezone="Asia/Kolkata", id=uuid.uuid4())
    assert RULES in system_prompt(user, [], "", reply_style="spoken")
    assert RULES not in system_prompt(user, [], "", reply_style="conversational")


def test_settings_ignore_unknown_saved_values():
    assert set(voice_settings.DEFAULTS) == {"mode", "listen", "speak", "voice", "live_key", "live_voice", "speed"}


async def test_google_speaks_wav(monkeypatch):
    import base64

    asked = []

    def answer(req):
        asked.append(req)
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "models/gemini-9-flash-tts"}, {"id": "models/gemini-9-flash-lite-tts"}]})
        return httpx.Response(200, json={"steps": [{"type": "model_output", "content": [{"type": "audio", "data": base64.b64encode(b"\0\0" * 10).decode()}]}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(speech.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    audio, kind = await speech.speak("google", f"g-{uuid.uuid4()}", "Kore", "Hello")
    assert audio[:4] == b"RIFF" and kind == "audio/wav" and json.loads(asked[-1].content)["model"] == "gemini-9-flash-lite-tts"


async def test_openai_speaks_with_a_realtime_model_once_its_speech_models_are_gone(monkeypatch):
    import base64

    import websockets

    from app.media import models

    got, path = [], []

    async def serve(ws):
        path.append((ws.request.path, ws.request.headers["Authorization"]))
        async for raw in ws:
            got.append(json.loads(raw))
            if got[-1]["type"] == "response.create":
                for event in ({"type": "response.output_audio.delta", "delta": base64.b64encode(b"\1\0" * 5).decode()}, {"type": "response.done"}):
                    await ws.send(json.dumps(event))

    async def listed(base, key):
        return ["gpt-6-luna", "gpt-realtime-2.1", "gpt-realtime-9-mini"]

    monkeypatch.setattr(models, "listed", listed)
    async with websockets.serve(serve, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(speech, "_base", lambda provider, key: f"http://127.0.0.1:{port}/v1")
        audio, kind = await speech.speak("openai", "k", "marin", "What time is it?")
    assert path == [("/v1/realtime?model=gpt-realtime-9-mini", "Bearer k")] and kind == "audio/wav" and audio.endswith(b"\1\0" * 5)
    assert got[0]["session"]["audio"]["output"]["voice"] == "marin" and got[1]["item"]["content"][0]["text"] == "<read>What time is it?</read>"


async def test_a_key_without_the_new_transcription_model_uses_the_older_one(monkeypatch):
    tried = []

    def answer(req):
        new = b"gpt-transcribe" in req.content
        tried.append(new)
        return httpx.Response(404, json={}) if new else httpx.Response(200, json={"text": "hi"})

    real = httpx.AsyncClient
    monkeypatch.setattr(speech.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    assert await speech.listen("openai", "k", b"x" * 900, "audio/webm", "en") == "hi" and tried == [True, False]
