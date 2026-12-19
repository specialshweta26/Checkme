"""Discord channel: Ed25519 request signing, interaction parsing, acknowledgements, follow-up vs DM delivery,
buttons, and the interactions route. Pure."""

from __future__ import annotations

import json
import time
import uuid
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.channels import discord as dmod
from app.channels import service
from app.channels.discord import DiscordChannel

KEY = Ed25519PrivateKey.generate()
PUB = KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def _settings(**kw):
    base = dict(discord_application_id="app1", discord_public_key=PUB, discord_bot_token="bot-tok")
    base.update(kw)
    return SimpleNamespace(**base)


class Recorder:
    def __init__(self, fail_webhook=False):
        self.calls: list[tuple[str, str, dict, dict]] = []
        self.fail_webhook = fail_webhook

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"null")
        self.calls.append((request.method, request.url.path, body, dict(request.headers)))
        if "/webhooks/" in request.url.path and self.fail_webhook:
            return httpx.Response(404, json={"code": 10015})
        if request.url.path.endswith("/users/@me/channels"):
            return httpx.Response(200, json={"id": "dm9"})
        if request.url.host == "cdn.discordapp.com":
            return httpx.Response(200, content=b"IMG", headers={"content-type": "image/png"})
        return httpx.Response(200, json={"id": "m1"})


def dc(rec=None, **kw):
    return DiscordChannel(settings=_settings(**kw), transport=httpx.MockTransport(rec or Recorder()))


def sign(raw: bytes, ts: str = "1700000000") -> dict:
    return {"X-Signature-Ed25519": KEY.sign(ts.encode() + raw).hex(), "X-Signature-Timestamp": ts}


def cmd(name, options=None, **kw):
    i = {"id": "i1", "type": 2, "token": "itok", "context": 1, "user": {"id": "77", "username": "ana"},
         "data": {"name": name, "options": options or []}}
    i.update(kw)
    return i


def test_enabled_and_verify():
    c = dc()
    assert c.enabled() and not dc(discord_bot_token="").enabled()
    raw = b'{"type":1}'
    h = sign(raw)
    assert c.verify(raw, h["X-Signature-Ed25519"], h["X-Signature-Timestamp"])
    assert not c.verify(raw + b" ", h["X-Signature-Ed25519"], h["X-Signature-Timestamp"])
    assert not c.verify(raw, "zz", "1") and not c.verify(raw, None, None)


def test_parse_commands():
    c = dc()
    [a] = c.parse_inbound(cmd("ask", [{"name": "message", "value": "plan my week"}]))
    assert (a.kind, a.text, a.address, a.channel, a.message_id) == ("text", "plan my week", "77", "discord", "i1")
    [l] = c.parse_inbound(cmd("link", [{"name": "code", "value": " ABC234 "}]))
    assert service.parse(l.text).kind == "link" and service.parse(l.text).arg == "ABC234"
    [u] = c.parse_inbound(cmd("use", [{"name": "name", "value": "tony"}]))
    assert service.parse(u.text).kind == "use" and service.parse(u.text).arg == "tony"
    for name, kind in (("agents", "agents"), ("new", "new"), ("stop", "stop"), ("help", "help")):
        [m] = c.parse_inbound(cmd(name))
        assert service.parse(m.text).kind == kind
    att = cmd("ask", [{"name": "message", "value": "what is this"}, {"name": "file", "value": "55"}])
    att["data"]["resolved"] = {"attachments": {"55": {"url": "https://cdn.discordapp.com/a/b.png", "content_type": "image/png", "filename": "b.png"}}}
    [f] = c.parse_inbound(att)
    assert (f.kind, f.media_id, f.filename) == ("image", "https://cdn.discordapp.com/a/b.png", "b.png")


def test_parse_component_and_ignores_guilds():
    c = dc()
    jid = uuid.uuid4()
    [b] = c.parse_inbound({"id": "i2", "type": 3, "context": 1, "user": {"id": "77"}, "data": {"custom_id": f"wa:ap:{jid}:0"}})
    assert b.kind == "button" and service.parse_button(b.button_id) == ("ap", jid, 0)
    assert c.parse_inbound(cmd("ask", [{"name": "message", "value": "x"}], guild_id="g1", context=0)) == []
    assert c.parse_inbound(cmd("ask", user={"id": "9", "bot": True})) == []


def test_acknowledge():
    c = dc()
    assert c.acknowledge({"type": 1}) == {"type": 1}
    assert c.acknowledge(cmd("ask")) == {"type": 5}
    assert c.acknowledge({"id": "x", "type": 3, "token": "t2", "context": 1, "user": {"id": "77"}}) == {"type": 6}
    guild = c.acknowledge(cmd("ask", guild_id="g1", context=0))
    assert guild["type"] == 4 and guild["data"]["flags"] == 64


async def test_replies_use_followups_then_dm():
    rec = Recorder()
    c = dc(rec)
    c.acknowledge(cmd("ask"))
    await c.send("77", {"type": "text", "text": "On it"})
    await c.send("77", {"type": "text", "text": "Done"})
    assert [(m, p) for m, p, *_ in rec.calls] == [("PATCH", "/api/v10/webhooks/app1/itok/messages/@original"), ("POST", "/api/v10/webhooks/app1/itok")]
    assert "authorization" not in rec.calls[0][3]  # webhook calls don't need the bot token
    c._tokens["77"]["at"] = time.monotonic() - 3600  # expired
    await c.send("77", {"type": "text", "text": "Later"})
    assert rec.calls[-2][1] == "/api/v10/users/@me/channels" and rec.calls[-1][1] == "/api/v10/channels/dm9/messages"
    assert rec.calls[-1][3]["authorization"] == "Bot bot-tok"


async def test_failed_followup_falls_back_to_dm():
    rec = Recorder(fail_webhook=True)
    c = dc(rec)
    c.acknowledge(cmd("ask"))
    await c.send("77", {"type": "text", "text": "x"})
    assert rec.calls[-1][1] == "/api/v10/channels/dm9/messages"


async def test_buttons_payload():
    rec = Recorder()
    jid = uuid.uuid4()
    await dc(rec).send("77", {"type": "buttons", "text": "Send?", "buttons": [[f"wa:ap:{jid}:0", "Approve"], [f"wa:dn:{jid}:0", "Deny"]]})
    row = rec.calls[-1][2]["components"][0]["components"]
    assert [(b["style"], b["custom_id"]) for b in row] == [(3, f"wa:ap:{jid}:0"), (4, f"wa:dn:{jid}:0")]
    assert rec.calls[-1][2]["allowed_mentions"] == {"parse": []}


async def test_download_only_cdn():
    data, mime = await dc().download("https://cdn.discordapp.com/a/b.png")
    assert data == b"IMG"
    with pytest.raises(service.SendError):
        await dc().download("https://evil.example/x")


async def test_startup_registers_dm_commands():
    rec = Recorder()
    await dc(rec).startup()
    method, path, body, _ = rec.calls[-1]
    assert method == "PUT" and path == "/api/v10/applications/app1/commands"
    assert {c["name"] for c in body} == {"ask", "link", "agents", "use", "new", "stop", "help"}
    assert all(c["contexts"] == [1, 2] for c in body)


def test_registered_and_always_answers():
    from app.channels import registry

    c = registry.get("discord")
    assert c is not None and c.always_answer and c.capabilities.buttons


@pytest.fixture
def client(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.channels import webhooks
    from app.db import get_db

    monkeypatch.setattr(dmod, "CHANNEL", dc())

    class DB:
        async def commit(self):
            pass

    async def fake_db():
        yield DB()

    handled: list = []

    async def claim(db, mid, channel="whatsapp"):
        return True

    async def handle(msg, session_factory=None):
        handled.append(msg)

    monkeypatch.setattr(service, "claim_message", claim)
    monkeypatch.setattr(service, "handle_inbound", handle)
    app = FastAPI()
    app.include_router(webhooks.router, prefix="/api")
    app.dependency_overrides[get_db] = fake_db
    c = TestClient(app)
    c.handled = handled
    yield c


def test_route_ping_and_signature(client):
    raw = json.dumps({"type": 1}).encode()
    assert client.post("/api/channels/discord/interactions", content=raw).status_code == 401
    r = client.post("/api/channels/discord/interactions", content=raw, headers=sign(raw))
    assert r.json() == {"type": 1}


def test_route_command_deferred_and_handled(client):
    raw = json.dumps(cmd("ask", [{"name": "message", "value": "hi"}])).encode()
    r = client.post("/api/channels/discord/interactions", content=raw, headers=sign(raw))
    assert r.json() == {"type": 5} and [m.text for m in client.handled] == ["hi"]
