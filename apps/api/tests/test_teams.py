"""Microsoft Teams channel: Bot Framework JWT checks (real RS256 keys), activity parsing, serviceUrl allowlist,
token caching, Adaptive Card buttons and the messages route. Pure."""

from __future__ import annotations

import json
import time
import uuid
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.channels import service
from app.channels import teams as tmod
from app.channels.teams import TeamsChannel, service_url_ok

PRIV = rsa.generate_private_key(public_exponent=65537, key_size=2048)
SVC = "https://smba.trafficmanager.net/emea"


class Keys:
    def get_signing_key_from_jwt(self, token):
        return SimpleNamespace(key=PRIV.public_key())


def _settings(**kw):
    base = dict(teams_app_id="app-1", teams_app_password="pw", teams_tenant_id="")
    base.update(kw)
    return SimpleNamespace(**base)


def token(**claims):
    c = {"iss": "https://api.botframework.com", "aud": "app-1", "exp": int(time.time()) + 600, "serviceurl": SVC}
    c.update(claims)
    return "Bearer " + jwt.encode(c, PRIV, algorithm="RS256")


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, request: httpx.Request):
        self.calls.append((str(request.url), request.content, dict(request.headers)))
        if "login.microsoftonline.com" in str(request.url):
            return httpx.Response(200, json={"access_token": "bf-token", "expires_in": 3600})
        return httpx.Response(200, json={"id": "act1"})


def tm(rec=None, **kw):
    return TeamsChannel(settings=_settings(**kw), transport=httpx.MockTransport(rec or Recorder()), jwk_client=Keys())


def act(**kw):
    a = {"type": "message", "id": "a1", "text": "hello", "serviceUrl": SVC,
         "from": {"id": "29:u", "name": "Ana", "aadObjectId": "aad1"},
         "conversation": {"id": "a:conv1", "conversationType": "personal", "tenantId": "t1"}}
    a.update(kw)
    return a


def test_verify_jwt():
    c = tm()
    assert c.verify(token(), SVC)
    assert not c.verify(token(aud="other"), SVC)
    assert not c.verify(token(iss="https://evil.example"), SVC)
    assert not c.verify(token(exp=int(time.time()) - 3600), SVC)
    assert not c.verify(token(serviceurl="https://smba.trafficmanager.net/amer"), SVC)
    assert not c.verify(None, SVC) and not c.verify("Basic x", SVC)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = "Bearer " + jwt.encode({"iss": "https://api.botframework.com", "aud": "app-1", "exp": int(time.time()) + 60, "serviceurl": SVC}, other, algorithm="RS256")
    assert not c.verify(forged, SVC)


def test_service_url_allowlist():
    assert service_url_ok(SVC) and service_url_ok("https://smba.botframework.com/x")
    assert not service_url_ok("http://smba.trafficmanager.net/") and not service_url_ok("https://evil.example/")
    assert not service_url_ok("https://trafficmanager.net.evil.example/")


def test_parse_personal_only():
    c = tm()
    [m] = c.parse_inbound(act())
    assert (m.address, m.text, m.channel, m.name) == (f"{SVC}|a:conv1", "hello", "teams", "Ana")
    assert c.parse_inbound(act(conversation={"id": "19:x", "conversationType": "channel"})) == []
    assert c.parse_inbound(act(conversation={"id": "19:x", "conversationType": "groupChat", "isGroup": True})) == []
    assert c.parse_inbound(act(serviceUrl="https://evil.example")) == []
    assert c.parse_inbound(act(type="conversationUpdate")) == []
    assert tm(teams_tenant_id="t2").parse_inbound(act()) == []
    jid = uuid.uuid4()
    [b] = c.parse_inbound(act(text="", value={"checkme": f"wa:ap:{jid}:0"}))
    assert b.kind == "button" and service.parse_button(b.button_id) == ("ap", jid, 0)


async def test_send_caches_token_and_posts_activity():
    rec = Recorder()
    c = tm(rec)
    await c.send(f"{SVC}|a:conv1", {"type": "text", "text": "**hi**"})
    await c.send(f"{SVC}|a:conv1", {"type": "text", "text": "again"})
    assert sum("login.microsoftonline.com/botframework.com" in u for u, *_ in rec.calls) == 1
    url, body, headers = rec.calls[-1]
    assert url == f"{SVC}/v3/conversations/a%3Aconv1/activities" and headers["authorization"] == "Bearer bf-token"
    assert json.loads(body) == {"type": "message", "textFormat": "markdown", "text": "again"}


async def test_buttons_are_adaptive_cards():
    rec = Recorder()
    jid = uuid.uuid4()
    await tm(rec).send(f"{SVC}|a:c", {"type": "buttons", "text": "Send?", "buttons": [[f"wa:ap:{jid}:0", "Approve"], [f"wa:dn:{jid}:0", "Deny"]]})
    card = json.loads(rec.calls[-1][1])["attachments"][0]["content"]
    assert [(a["data"]["checkme"], a["style"]) for a in card["actions"]] == [(f"wa:ap:{jid}:0", "positive"), (f"wa:dn:{jid}:0", "destructive")]


async def test_refuses_foreign_service_url():
    rec = Recorder()
    with pytest.raises(service.SendError):
        await tm(rec).send("https://evil.example|a:c", {"type": "text", "text": "x"})
    assert rec.calls == []  # no token was even fetched


def test_registered():
    from app.channels import registry

    assert registry.get("teams") is not None


@pytest.fixture
def client(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.channels import webhooks
    from app.db import get_db

    rec = Recorder()
    monkeypatch.setattr(tmod, "CHANNEL", tm(rec))

    class DB:
        async def commit(self):
            pass

    async def fake_db():
        yield DB()

    handled = []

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
    c.handled, c.rec = handled, rec
    yield c


def test_route(client):
    assert client.post("/api/channels/teams/messages", json=act()).status_code == 401
    r = client.post("/api/channels/teams/messages", json=act(), headers={"Authorization": token()})
    assert r.status_code == 200 and r.json()["accepted"] == 1
    assert client.handled[0].text == "hello"
    assert any(json.loads(b or b"{}").get("type") == "typing" for u, b, _ in client.rec.calls if "/activities" in u)
