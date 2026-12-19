"""Telegram channel: update parsing, secret check, Bot API payloads (mock transport), HTML formatting and fallback,
file download and the webhook route. Pure."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import httpx
import pytest

from app.channels import service
from app.channels.formatting import to_telegram_html
from app.channels.telegram import TelegramChannel, plain


def _settings(**kw):
    base = dict(telegram_bot_token="123:abc", telegram_webhook_secret="s3cret", telegram_bot_username="checkme_bot",
                public_web_url="https://app.example")
    base.update(kw)
    return SimpleNamespace(**base)


class Recorder:
    def __init__(self, fail_parse_once=False):
        self.calls: list[tuple[str, dict]] = []
        self.fail_parse_once = fail_parse_once

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/file/"):
            return httpx.Response(200, content=b"OggS", headers={"content-type": "audio/ogg"})
        method = path.rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body))
        if method == "sendMessage" and self.fail_parse_once and body.get("parse_mode"):
            self.fail_parse_once = False
            return httpx.Response(400, json={"ok": False, "description": "Bad Request: can't parse entities"})
        if method == "getFile":
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "voice/f.oga", "file_size": 4}})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})


def tg(rec=None, **kw):
    return TelegramChannel(settings=_settings(**kw), transport=httpx.MockTransport(rec or Recorder()))


def _msg(**m):
    base = {"message_id": 5, "date": 1700000000, "chat": {"id": 42, "type": "private"}, "from": {"id": 42, "first_name": "Ana", "last_name": "B"}}
    base.update(m)
    return {"update_id": 900, "message": base}


def test_enabled_needs_token_and_secret():
    assert tg().enabled()
    assert not tg(telegram_webhook_secret="").enabled()
    assert not tg(telegram_bot_token="").enabled()


def test_verify_secret():
    c = tg()
    assert c.verify("s3cret")
    assert not c.verify("nope") and not c.verify(None)
    assert not tg(telegram_webhook_secret="").verify("")


def test_parse_text_start_media_callback():
    c = tg()
    [t] = c.parse_inbound(_msg(text="hello"))
    assert (t.kind, t.text, t.address, t.channel, t.name) == ("text", "hello", "42", "telegram", "Ana B")
    assert t.message_id == "m42:5"
    [s] = c.parse_inbound(_msg(text="/start ABC234"))
    assert s.text == "link ABC234" and service.parse(s.text).kind == "link"
    [h] = c.parse_inbound(_msg(text="/start"))
    assert service.parse(h.text).kind == "help"
    [p] = c.parse_inbound(_msg(photo=[{"file_id": "small", "file_size": 10}, {"file_id": "big", "file_size": 900}], caption="look"))
    assert (p.kind, p.media_id, p.text) == ("image", "big", "look")
    [v] = c.parse_inbound(_msg(voice={"file_id": "v1", "mime_type": "audio/ogg"}))
    assert (v.kind, v.media_id) == ("audio", "v1")
    [d] = c.parse_inbound(_msg(document={"file_id": "d1", "file_name": "a.pdf", "mime_type": "application/pdf"}))
    assert (d.kind, d.filename) == ("document", "a.pdf")
    jid = uuid.uuid4()
    [b] = c.parse_inbound({"update_id": 1, "callback_query": {"id": "cb9", "from": {"id": 42}, "data": f"wa:ap:{jid}:0",
                                                              "message": {"chat": {"id": 42, "type": "private"}}}})
    assert (b.kind, b.button_id, b.extra["callback_id"]) == ("button", f"wa:ap:{jid}:0", "cb9")
    assert service.parse_button(b.button_id) == ("ap", jid, 0)


def test_parse_ignores_groups_bots_and_edits():
    c = tg()
    assert c.parse_inbound(_msg(text="hi", chat={"id": -5, "type": "group"})) == []
    assert c.parse_inbound(_msg(text="hi", **{"from": {"id": 9, "is_bot": True}})) == []
    assert c.parse_inbound({"update_id": 2, "edited_message": {"text": "x"}}) == []
    assert c.parse_inbound("junk") == []


async def test_send_text_buttons_media():
    rec = Recorder()
    c = tg(rec)
    await c.send("42", {"type": "text", "text": "<b>hi</b>"})
    method, body = rec.calls[-1]
    assert method == "sendMessage" and body["parse_mode"] == "HTML" and body["chat_id"] == "42"
    jid = uuid.uuid4()
    await c.send("42", {"type": "buttons", "text": "Approve?", "buttons": [[f"wa:ap:{jid}:0", "Approve"], [f"wa:dn:{jid}:0", "Deny"]]})
    kb = rec.calls[-1][1]["reply_markup"]["inline_keyboard"]
    assert kb == [[{"text": "Approve", "callback_data": f"wa:ap:{jid}:0"}], [{"text": "Deny", "callback_data": f"wa:dn:{jid}:0"}]]
    assert all(len(row[0]["callback_data"].encode()) <= 64 for row in kb)
    await c.send("42", {"type": "media", "url": "https://f.example/x.png", "kind": "image"})
    assert rec.calls[-1][0] == "sendPhoto"
    await c.send("42", {"type": "media", "url": "https://f.example/x.pdf", "kind": "document", "filename": "x.pdf"})
    assert rec.calls[-1] == ("sendDocument", {"chat_id": "42", "document": "https://f.example/x.pdf", "caption": "x.pdf"})


async def test_unparseable_html_is_resent_as_plain_text():
    rec = Recorder(fail_parse_once=True)
    await tg(rec).send("42", {"type": "text", "text": "<b>broken &amp; ok"})
    assert rec.calls[-1][1].get("parse_mode") is None and rec.calls[-1][1]["text"] == "broken & ok"


async def test_errors_never_include_the_token():
    def fail(request):
        return httpx.Response(403, json={"ok": False, "description": "Forbidden: bot was blocked by the user"})

    c = TelegramChannel(settings=_settings(), transport=httpx.MockTransport(fail))
    with pytest.raises(service.SendError) as exc:
        await c.send("42", {"type": "text", "text": "x"})
    assert "123:abc" not in str(exc.value) and "403" in str(exc.value)


async def test_download():
    data, mime = await tg().download("v1")
    assert data == b"OggS" and mime == "audio/ogg"


def test_link_info_deep_link():
    info = tg().link_info("ABC234")
    assert info["deep_link"] == "https://t.me/checkme_bot?start=ABC234" and "@checkme_bot" in info["instructions"]


async def test_startup_registers_webhook():
    rec = Recorder()
    await tg(rec).startup()
    hook = next(b for m, b in rec.calls if m == "setWebhook")
    assert hook["url"] == "https://app.example/api/channels/telegram/webhook" and hook["secret_token"] == "s3cret"
    assert hook["allowed_updates"] == ["message", "callback_query"]


def test_html_formatting():
    out = to_telegram_html("## Title\n**bold** and *it* <script> `a<b` [link](https://x.example/?a=1&b=2)\n```\nif a < b:\n```")
    assert "<b>Title</b>" in out and "<b>bold</b>" in out and "<i>it</i>" in out
    assert "&lt;script&gt;" in out and "<code>a&lt;b</code>" in out
    assert '<a href="https://x.example/?a=1&amp;b=2">link</a>' in out and "<pre>if a &lt; b:</pre>" in out
    assert plain(out).startswith("Title")


def test_registered():
    from app.channels import registry

    c = registry.get("telegram")
    assert c is not None and c.capabilities.buttons and c.capabilities.markup == "html"


# ---- webhook route ----


@pytest.fixture
def client(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.channels import telegram as tgmod
    from app.channels import webhooks
    from app.db import get_db

    rec = Recorder()
    monkeypatch.setattr(tgmod, "CHANNEL", tg(rec))

    class DB:
        async def commit(self):
            pass

    async def fake_db():
        yield DB()

    seen: set = set()
    handled: list = []

    async def claim(db, mid, channel="whatsapp"):
        key = (channel, mid)
        if key in seen:
            return False
        seen.add(key)
        return True

    async def handle(msg, session_factory=None):
        handled.append(msg)
        return "ok"

    monkeypatch.setattr(service, "claim_message", claim)
    monkeypatch.setattr(service, "handle_inbound", handle)
    app = FastAPI()
    app.include_router(webhooks.router, prefix="/api")
    app.dependency_overrides[get_db] = fake_db
    c = TestClient(app)
    c.handled = handled
    c.rec = rec
    yield c


def test_webhook_rejects_missing_secret(client):
    assert client.post("/api/channels/telegram/webhook", json=_msg(text="hi")).status_code == 401
    assert client.post("/api/channels/telegram/webhook", json=_msg(text="hi"), headers={"X-Telegram-Bot-Api-Secret-Token": "x"}).status_code == 401


def test_webhook_accepts_once_and_shows_typing(client):
    h = {"X-Telegram-Bot-Api-Secret-Token": "s3cret"}
    r = client.post("/api/channels/telegram/webhook", json=_msg(text="hi"), headers=h)
    assert r.status_code == 200 and r.json()["accepted"] == 1
    assert client.post("/api/channels/telegram/webhook", json=_msg(text="hi"), headers=h).json()["accepted"] == 0
    assert [m.text for m in client.handled] == ["hi"]
    assert ("sendChatAction", {"chat_id": "42", "action": "typing"}) in client.rec.calls


def test_webhook_answers_callbacks(client):
    h = {"X-Telegram-Bot-Api-Secret-Token": "s3cret"}
    upd = {"update_id": 3, "callback_query": {"id": "cb1", "from": {"id": 42}, "data": "wa:op:x:0", "message": {"chat": {"id": 42, "type": "private"}}}}
    assert client.post("/api/channels/telegram/webhook", json=upd, headers=h).json()["accepted"] == 1
    assert ("answerCallbackQuery", {"callback_query_id": "cb1"}) in client.rec.calls


def test_webhook_404_when_off(client, monkeypatch):
    from app.channels import telegram as tgmod

    monkeypatch.setattr(tgmod, "CHANNEL", tg(telegram_bot_token=""))
    assert client.post("/api/channels/telegram/webhook", json={}, headers={"X-Telegram-Bot-Api-Secret-Token": "s3cret"}).status_code == 404
