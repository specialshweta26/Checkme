"""Slack channel: request signing, event and interaction parsing, Block Kit payloads (mock transport), mrkdwn,
the webhook routes and the "Add to Slack" install. Pure."""

from __future__ import annotations

import json
import time
import uuid
from types import SimpleNamespace
from urllib.parse import urlencode

import httpx
import pytest

from app.channels import service
from app.channels.formatting import to_slack
from app.channels.slack import SlackChannel, signature

SECRET = "slack-signing"


def _settings(**kw):
    base = dict(slack_signing_secret=SECRET, slack_bot_token="xoxb-1", slack_client_id="", slack_client_secret="",
                slack_app_id="A1", public_web_url="https://app.example")
    base.update(kw)
    return SimpleNamespace(**base)


class Recorder:
    def __init__(self):
        self.calls: list[tuple[str, dict, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        if request.url.host == "files.slack.com":
            self.calls.append(("file", {}, dict(request.headers)))
            return httpx.Response(200, content=b"PNG", headers={"content-type": "image/png"})
        try:
            body = json.loads(request.content or b"{}")
        except ValueError:
            body = dict(httpx.QueryParams(request.content.decode()))
        self.calls.append((method, body, dict(request.headers)))
        if method == "conversations.open":
            return httpx.Response(200, json={"ok": True, "channel": {"id": "D42"}})
        if method == "oauth.v2.access":
            return httpx.Response(200, json={"ok": True, "access_token": "xoxb-new", "team": {"id": "T9", "name": "Acme"},
                                             "bot_user_id": "B1", "authed_user": {"id": "U7"}, "app_id": "A1"})
        return httpx.Response(200, json={"ok": True, "ts": "1.2"})


def sl(rec=None, tokens=None, **kw):
    return SlackChannel(settings=_settings(**kw), transport=httpx.MockTransport(rec or Recorder()),
                        tokens={"T1": "xoxb-1"} if tokens is None else tokens)


def _signed(body: bytes, ts: int | None = None) -> dict:
    ts = ts or int(time.time())
    return {"X-Slack-Request-Timestamp": str(ts), "X-Slack-Signature": signature(SECRET, str(ts), body)}


def _event(**ev):
    e = {"type": "message", "channel_type": "im", "user": "U1", "text": "hello", "ts": "1.1", "channel": "D1"}
    e.update(ev)
    return {"type": "event_callback", "team_id": "T1", "event_id": "Ev1", "event": e}


def test_enabled():
    assert sl().enabled()
    assert not sl(slack_signing_secret="").enabled()
    assert not sl(slack_bot_token="").enabled()
    assert sl(slack_bot_token="", slack_client_id="c", slack_client_secret="s").enabled()


def test_verify_signature_and_replay_window():
    c = sl()
    body = b'{"a":1}'
    h = _signed(body)
    assert c.verify(body, h["X-Slack-Request-Timestamp"], h["X-Slack-Signature"])
    assert not c.verify(body + b" ", h["X-Slack-Request-Timestamp"], h["X-Slack-Signature"])
    old = _signed(body, int(time.time()) - 600)
    assert not c.verify(body, old["X-Slack-Request-Timestamp"], old["X-Slack-Signature"])
    assert not c.verify(body, None, None) and not c.verify(body, "x", "v0=1")


def test_parse_dm_only_people():
    c = sl()
    [m] = c.parse_inbound(_event())
    assert (m.address, m.text, m.channel, m.message_id) == ("T1:U1", "hello", "slack", "Ev1")
    assert c.parse_inbound(_event(bot_id="B1")) == []
    assert c.parse_inbound(_event(subtype="message_changed")) == []
    assert c.parse_inbound(_event(channel_type="channel")) == []
    assert c.parse_inbound({"type": "url_verification"}) == []
    [f] = c.parse_inbound(_event(subtype="file_share", files=[{"mimetype": "image/png", "name": "a.png",
                                                                "url_private_download": "https://files.slack.com/files-pri/T1-F1/a.png"}]))
    assert (f.kind, f.filename) == ("image", "a.png") and f.media_id.startswith("https://files.slack.com/")


def test_parse_interaction():
    jid = uuid.uuid4()
    payload = {"type": "block_actions", "trigger_id": "tr1", "user": {"id": "U1", "team_id": "T1"}, "team": {"id": "T1"},
               "actions": [{"value": f"wa:ap:{jid}:0", "text": {"text": "Approve"}}]}
    [b] = sl().parse_interaction(payload)
    assert (b.kind, b.address, b.button_id) == ("button", "T1:U1", f"wa:ap:{jid}:0")
    assert service.parse_button(b.button_id) == ("ap", jid, 0)
    assert sl().parse_interaction({"type": "view_submission"}) == []


async def test_send_opens_dm_once_and_posts_blocks():
    rec = Recorder()
    c = sl(rec)
    await c.send("T1:U1", {"type": "text", "text": "*hi*"})
    await c.send("T1:U1", {"type": "text", "text": "again"})
    assert [m for m, *_ in rec.calls].count("conversations.open") == 1
    method, body, headers = rec.calls[-1]
    assert method == "chat.postMessage" and body["channel"] == "D42" and headers["authorization"] == "Bearer xoxb-1"
    jid = uuid.uuid4()
    await c.send("T1:U1", {"type": "buttons", "text": "Send it?", "buttons": [[f"wa:ap:{jid}:0", "Approve"], [f"wa:dn:{jid}:0", "Deny"]]})
    blocks = rec.calls[-1][1]["blocks"]
    els = blocks[1]["elements"]
    assert [e["value"] for e in els] == [f"wa:ap:{jid}:0", f"wa:dn:{jid}:0"]
    assert [e.get("style") for e in els] == ["primary", "danger"]
    await c.send("T1:U1", {"type": "media", "url": "https://f.example/r.pdf", "filename": "r.pdf"})
    assert rec.calls[-1][1]["text"] == "<https://f.example/r.pdf|r.pdf>"


async def test_send_without_install_fails_cleanly():
    c = sl(tokens={}, slack_bot_token="")
    with pytest.raises(service.SendError):
        await c.send("T5:U1", {"type": "text", "text": "x"})


async def test_download_uses_bot_token_and_only_slack_hosts():
    rec = Recorder()
    data, mime = await sl(rec).download("https://files.slack.com/files-pri/T1-F1/a.png")
    assert data == b"PNG" and rec.calls[-1][2]["authorization"] == "Bearer xoxb-1"
    with pytest.raises(service.SendError):
        await sl().download("https://evil.example/x")


def test_mrkdwn():
    out = to_slack("**bold** *it* <x> & [docs](https://d.example) `a<b`")
    assert out == "*bold* _it_ &lt;x&gt; &amp; <https://d.example|docs> `a&lt;b`"


def test_install_url_and_describe():
    c = sl(slack_client_id="cid", slack_client_secret="cs")
    url = c.install_url("STATE")
    assert url.startswith("https://slack.com/oauth/v2/authorize?") and "client_id=cid" in url and "state=STATE" in url
    assert "redirect_uri=https%3A%2F%2Fapp.example%2Fapi%2Fchannels%2Fslack%2Foauth%2Fcallback" in url
    assert c.describe()["install"] is True and sl().describe()["install"] is False


# ---- routes ----


@pytest.fixture
def client(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.channels import slack as slmod
    from app.channels import webhooks
    from app.db import get_db
    from app.deps import current_user

    rec = Recorder()
    ch = sl(rec, slack_client_id="cid", slack_client_secret="cs")
    monkeypatch.setattr(slmod, "CHANNEL", ch)
    user = SimpleNamespace(id=uuid.uuid4())

    class DB:
        def __init__(self):
            self.rows = {}
            self.added = []

        async def get(self, model, key):
            return self.rows.get(key)

        def add(self, row):
            self.added.append(row)

        async def execute(self, *a, **k):
            return None

        async def commit(self):
            pass

    db = DB()

    async def fake_db():
        yield db

    async def me():
        return user

    seen: set = set()
    handled: list = []
    attached: list = []

    async def claim(db_, mid, channel="whatsapp"):
        if (channel, mid) in seen:
            return False
        seen.add((channel, mid))
        return True

    async def handle(msg, session_factory=None):
        handled.append(msg)

    async def attach(db_, user_id, address, name="", channel="whatsapp"):
        attached.append((user_id, address, channel))

    monkeypatch.setattr(service, "claim_message", claim)
    monkeypatch.setattr(service, "handle_inbound", handle)
    monkeypatch.setattr(service, "attach", attach)
    app = FastAPI()
    app.include_router(webhooks.router, prefix="/api")
    app.dependency_overrides[get_db] = fake_db
    app.dependency_overrides[current_user] = me
    c = TestClient(app)
    c.handled, c.attached, c.db, c.user, c.rec = handled, attached, db, user, rec
    yield c


def _post(client, path, body: bytes, ctype="application/json", ts=None):
    return client.post(path, content=body, headers={**_signed(body, ts), "Content-Type": ctype})


def test_url_verification_needs_signature(client):
    body = json.dumps({"type": "url_verification", "challenge": "abc"}).encode()
    assert client.post("/api/channels/slack/events", content=body).status_code == 401
    r = _post(client, "/api/channels/slack/events", body)
    assert r.status_code == 200 and r.json() == {"challenge": "abc"}


def test_events_accepted_once(client):
    body = json.dumps(_event()).encode()
    assert _post(client, "/api/channels/slack/events", body).json()["accepted"] == 1
    assert _post(client, "/api/channels/slack/events", body).json()["accepted"] == 0
    assert [m.address for m in client.handled] == ["T1:U1"]
    stale = _post(client, "/api/channels/slack/events", body, ts=int(time.time()) - 3600)
    assert stale.status_code == 401


def test_interactions(client):
    payload = {"type": "block_actions", "trigger_id": "t1", "user": {"id": "U1"}, "team": {"id": "T1"}, "actions": [{"value": "wa:op:x:0"}]}
    body = urlencode({"payload": json.dumps(payload)}).encode()
    r = _post(client, "/api/channels/slack/interactions", body, "application/x-www-form-urlencoded")
    assert r.status_code == 200 and client.handled[-1].kind == "button"


def test_install_flow_stores_encrypted_token_and_links_installer(client):
    from app.security import decrypt, sign_state

    url = client.get("/api/channels/slack/install").json()["url"]
    assert "client_id=cid" in url
    state = sign_state({"u": str(client.user.id), "k": "slack-install"})
    r = client.get("/api/channels/slack/oauth/callback", params={"code": "c1", "state": state}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/connectors?channels=slack&result=installed")
    row = client.db.added[0]
    assert row.team_id == "T9" and decrypt(row.token_enc) == "xoxb-new" and "xoxb-new" not in row.token_enc
    assert client.attached == [(client.user.id, "T9:U7", "slack")]


def test_install_rejects_someone_elses_state(client):
    from app.security import sign_state

    state = sign_state({"u": str(uuid.uuid4()), "k": "slack-install"})
    assert client.get("/api/channels/slack/oauth/callback", params={"code": "c", "state": state}).status_code == 400
