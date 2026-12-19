"""Native email channel: allowlist (empty denies all), sender authentication, loop protection, quoted-text
stripping, threading headers, SMTP send, IMAP fetch and IDLE against fakes, and one worker pass. Pure."""

from __future__ import annotations

import asyncio
import socket
from email.message import EmailMessage
from types import SimpleNamespace

import pytest

from app.channels import mail, service
from app.channels.mail import MailChannel, allowed, authenticated, parse_allowlist, strip_quoted


def _settings(**kw):
    base = dict(channel_email_address="agent@checkme.example", channel_email_username="", channel_email_password="pw",
                channel_email_imap_host="imap.example", channel_email_imap_port=993, channel_email_smtp_host="smtp.example",
                channel_email_smtp_port=587, channel_email_allowed_senders="*", channel_email_require_auth=True,
                channel_email_poll_s=60)
    base.update(kw)
    return SimpleNamespace(**base)


def raw_mail(sender="ana@acme.example", subject="Plan", body="Book a table for 4", auth="dmarc=pass header.from=acme.example",
             attach: bytes | None = None, **headers) -> bytes:
    m = EmailMessage()
    m["From"] = f"Ana <{sender}>"
    m["To"] = "agent@checkme.example"
    m["Subject"] = subject
    m["Message-ID"] = "<m1@acme.example>"
    if auth:
        m["Authentication-Results"] = f"mx.example; {auth}"
    for k, v in headers.items():
        m[k.replace("_", "-")] = v
    m.set_content(body)
    if attach is not None:
        m.add_attachment(attach, maintype="application", subtype="pdf", filename="q.pdf")
    return m.as_bytes()


def test_allowlist():
    assert parse_allowlist("a@x.com, @acme.example ;*") == ["a@x.com", "@acme.example", "*"]
    assert not allowed("a@x.com", [])  # empty = deny-all
    assert allowed("A@X.com", ["a@x.com"]) and not allowed("b@x.com", ["a@x.com"])
    assert allowed("b@acme.example", ["@acme.example"]) and not allowed("b@evil-acme.example", ["@acme.example"])
    assert allowed("anyone@any.example", ["*"])


def test_authenticated():
    import email

    def msg(h):
        m = email.message_from_string(f"Authentication-Results: mx; {h}\n\nx")
        return m

    assert authenticated(msg("spf=pass; dkim=fail; dmarc=pass"), "a@acme.example")
    assert authenticated(msg("dkim=pass header.d=acme.example; dmarc=none"), "a@mail.acme.example")
    assert not authenticated(msg("dkim=pass header.d=evil.example; dmarc=fail"), "a@acme.example")
    assert not authenticated(msg("spf=pass"), "a@acme.example")


def test_strip_quoted():
    text = "Yes, go ahead.\n\nOn Mon, 1 Jan 2026 at 10:00, Checkme <agent@x> wrote:\n> Approve?\n"
    assert strip_quoted(text) == "Yes, go ahead."
    assert strip_quoted("Thanks\n-- \nAna\nCEO") == "Thanks"


def test_parse_checks_allowlist_auth_and_loops():
    assert MailChannel(_settings(channel_email_allowed_senders="")).parse_raw(raw_mail()) == []
    c = MailChannel(_settings())
    [m] = c.parse_raw(raw_mail())
    assert (m.address, m.text, m.channel, m.name, m.message_id) == ("ana@acme.example", "Book a table for 4", "email", "Ana", "<m1@acme.example>")
    assert c.parse_raw(raw_mail(auth="dmarc=fail")) == []
    assert c.parse_raw(raw_mail(auth="")) == []
    assert MailChannel(_settings(channel_email_require_auth=False)).parse_raw(raw_mail(auth=""))
    assert c.parse_raw(raw_mail(Auto_Submitted="auto-replied")) == []
    assert c.parse_raw(raw_mail(List_Id="<list.example>")) == []
    assert c.parse_raw(raw_mail(sender="agent@checkme.example")) == []
    assert c.parse_raw(b"From: nobody\n\nno address") == []


def test_parse_link_code_subject_and_attachment():
    c = MailChannel(_settings())
    [l] = c.parse_raw(raw_mail(subject="link abc234", body=""))
    assert l.text == "link ABC234" and service.parse(l.text).kind == "link"
    [s] = c.parse_raw(raw_mail(subject="Summarise my week", body=""))
    assert s.text == "Summarise my week"
    [a] = c.parse_raw(raw_mail(attach=b"%PDF-1"))
    assert a.kind == "document" and a.filename == "q.pdf" and a.media_id.startswith("mem:")
    data, mime = asyncio.run(c.download(a.media_id))
    assert data == b"%PDF-1" and mime == "application/pdf"
    with pytest.raises(service.SendError):
        asyncio.run(c.download(a.media_id))  # one use


def test_reply_threads_and_degrades_buttons():
    import uuid

    c = MailChannel(_settings())
    c.parse_raw(raw_mail(subject="Plan"))
    jid = uuid.uuid4()
    msg = c.build("ana@acme.example", {"type": "buttons", "text": "Send it?", "buttons": [[f"wa:ap:{jid}:0", "Approve"], [f"wa:dn:{jid}:0", "Deny"]]})
    assert msg["Subject"] == "Re: Plan" and msg["In-Reply-To"] == "<m1@acme.example>" and msg["Auto-Submitted"] == "auto-replied"
    assert "Reply YES to approve or NO to deny." in msg.get_body(("plain",)).get_content()
    assert msg.get_body(("html",)) is not None
    fresh = c.build("new@acme.example", {"type": "text", "text": "Hi"})
    assert fresh["Subject"] == "Re: Checkme" and fresh["In-Reply-To"] is None


async def test_send_over_smtp(monkeypatch):
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            self.host, self.port = host, port

        def starttls(self, context=None):
            sent.append("tls")

        def login(self, user, pw):
            sent.append(("login", user))

        def send_message(self, msg):
            sent.append(("msg", msg["To"]))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    await MailChannel(_settings()).send("ana@acme.example", {"type": "text", "text": "Done"})
    assert sent == ["tls", ("login", "agent@checkme.example"), ("msg", "ana@acme.example")]


class FakeIMAP:
    def __init__(self, raws, lines=None, idle=True):
        self.raws = raws
        self.seen = []
        self.capabilities = ("IMAP4REV1", "IDLE") if idle else ("IMAP4REV1",)
        self.lines = list(lines or [])
        self.sent = []

    def uid(self, cmd, *args):
        if cmd == "search":
            return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.raws)))]
        if cmd == "fetch":
            return "OK", [(b"1 (RFC822 {10}", self.raws[int(args[0]) - 1]), b")"]
        if cmd == "store":
            self.seen.append(args[0])
            return "OK", []

    def _new_tag(self):
        return b"A1"

    def send(self, data):
        self.sent.append(data)

    def readline(self):
        if not self.lines:
            raise socket.timeout()
        return self.lines.pop(0)

    def socket(self):
        return SimpleNamespace(settimeout=lambda t: None)


def test_fetch_unseen_marks_seen():
    imap = FakeIMAP([b"a", b"b"])
    assert MailChannel(_settings()).fetch_unseen(imap) == [b"a", b"b"]
    assert imap.seen == [b"1", b"2"]


def test_idle_detects_new_mail_and_ends_cleanly():
    imap = FakeIMAP([], lines=[b"+ idling\r\n", b"* 3 EXISTS\r\n", b"A1 OK IDLE terminated\r\n"])
    assert MailChannel.idle(imap, 5) is True
    assert imap.sent == [b"A1 IDLE\r\n", b"DONE\r\n"]
    assert MailChannel.idle(FakeIMAP([], idle=False), 5) is False


async def test_worker_claims_and_handles(monkeypatch):
    c = MailChannel(_settings())
    calls = {"n": 0}

    def once():
        calls["n"] += 1
        if calls["n"] > 1:
            raise asyncio.CancelledError
        return [raw_mail(), raw_mail()]  # the same Message-ID twice

    monkeypatch.setattr(c, "_loop_once", once)
    seen, handled = set(), []

    async def claim(db, mid, channel="whatsapp"):
        if (channel, mid) in seen:
            return False
        seen.add((channel, mid))
        return True

    async def handle(msg, session_factory=None):
        handled.append(msg)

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
    assert [m.address for m in handled] == ["ana@acme.example"]


def test_registered_and_wording():
    from app.channels import registry

    c = registry.get("email")
    assert c is not None and not c.capabilities.buttons and not c.capabilities.media
    assert "This address isn't connected" in service.unknown_text("email")
    info = MailChannel(_settings()).link_info("ABC234")
    assert info["deep_link"] == "mailto:agent@checkme.example?subject=link%20ABC234"
