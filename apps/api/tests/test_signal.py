"""Signal channel through a self-hosted signal-cli-rest-api: off without settings, envelope parsing (DMs only),
styled send, YES/NO approvals, attachment download and one worker pass. Pure."""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import httpx
import pytest

from app.channels import service
from app.channels.signal import SignalChannel, to_signal


def _settings(**kw):
    base = dict(signal_api_url="http://signal-api:8080", signal_number="+15550001111", signal_api_token="")
    base.update(kw)
    return SimpleNamespace(**base)


class Recorder:
    def __init__(self, inbox=None):
        self.calls = []
        self.inbox = inbox or []

    def __call__(self, request: httpx.Request):
        self.calls.append((request.method, str(request.url), json.loads(request.content or b"null"), dict(request.headers)))
        if "/v1/receive/" in request.url.path:
            out, self.inbox = self.inbox, []
            return httpx.Response(200, json=out)
        if "/v1/attachments/" in request.url.path:
            return httpx.Response(200, content=b"OGG", headers={"content-type": "audio/ogg"})
        return httpx.Response(201, json={"timestamp": "1700"})


def sg(rec=None, **kw):
    return SignalChannel(settings=_settings(**kw), transport=httpx.MockTransport(rec or Recorder()))


def env(**dm):
    d = {"timestamp": 1700000000123, "message": "hello"}
    d.update(dm)
    return {"envelope": {"sourceNumber": "+447700900123", "sourceUuid": "1b4e28ba-2fa1-11d2-883f-0016d3cca427", "sourceName": "Ana", "dataMessage": d}}


def test_enabled_only_when_hosted():
    assert sg().enabled()
    assert not sg(signal_api_url="").enabled()
    assert not sg(signal_number="").enabled()
    assert not sg(signal_api_url="file:///x").enabled()


def test_parse_dm_only():
    c = sg()
    [m] = c.parse_inbound(env())
    assert (m.address, m.text, m.channel, m.name, m.message_id) == ("+447700900123", "hello", "signal", "Ana", "+447700900123:1700000000123")
    assert c.parse_inbound(env(groupInfo={"groupId": "g"})) == []
    assert c.parse_inbound({"envelope": {"sourceNumber": "+447700900123", "receiptMessage": {}}}) == []
    assert c.parse_inbound({"envelope": {"sourceNumber": "+447700900123", "typingMessage": {}}}) == []
    hidden = env()
    hidden["envelope"]["sourceNumber"] = None
    assert c.parse_inbound(hidden)[0].address == "1b4e28ba-2fa1-11d2-883f-0016d3cca427"
    [a] = c.parse_inbound(env(message="", attachments=[{"id": "att1.ogg", "contentType": "audio/ogg"}]))
    assert (a.kind, a.media_id) == ("audio", "att1.ogg")
    assert c.parse_inbound(env(message="")) == []


async def test_send_styled_and_approvals_as_text():
    rec = Recorder()
    c = sg(rec, signal_api_token="tok")
    await c.send("+447700900123", {"type": "text", "text": "**hi**"})
    method, url, body, headers = rec.calls[-1]
    assert (method, url) == ("POST", "http://signal-api:8080/v2/send")
    assert body == {"number": "+15550001111", "recipients": ["+447700900123"], "message": "**hi**", "text_mode": "styled"}
    assert headers["authorization"] == "Bearer tok"
    jid = uuid.uuid4()
    await c.send("+447700900123", {"type": "buttons", "text": "Send?", "buttons": [[f"wa:ap:{jid}:0", "Approve"], [f"wa:dn:{jid}:0", "Deny"]]})
    assert "Reply YES to approve or NO to deny." in rec.calls[-1][2]["message"]


async def test_download_checks_id():
    data, mime = await sg().download("att1.ogg")
    assert data == b"OGG"
    with pytest.raises(service.SendError):
        await sg().download("../../etc/passwd")


def test_formatting():
    assert to_signal("## Plan\n~~old~~ [docs](https://d.example)") == "**Plan**\n~old~ docs (https://d.example)"


async def test_worker_pass(monkeypatch):
    rec = Recorder(inbox=[env(), env()])
    c = sg(rec)
    handled = []
    seen = set()

    async def claim(db, mid, channel="whatsapp"):
        if mid in seen:
            return False
        seen.add(mid)
        return True

    async def handle(msg, session_factory=None):
        handled.append(msg)
        raise asyncio.CancelledError  # stop after the first message

    class DB:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def commit(self):
            pass

    monkeypatch.setattr(service, "claim_message", claim)
    monkeypatch.setattr(service, "handle_inbound", handle)
    with pytest.raises(asyncio.CancelledError):
        await c.worker(session_factory=DB)
    assert [m.text for m in handled] == ["hello"]
    assert rec.calls[0][1].startswith("http://signal-api:8080/v1/receive/+15550001111")


def test_registered_and_number_wording():
    from app.channels import registry

    assert registry.get("signal") is not None
    assert "This number isn't connected" in service.unknown_text("signal")
