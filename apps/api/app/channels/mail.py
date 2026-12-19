"""Native email on the channel registry: a Checkme mailbox people write to (IMAP IDLE in, SMTP out).

- Inbound: a background worker keeps an IMAP IDLE connection on the mailbox's INBOX, refreshed every 29 minutes.
  Each unseen message is parsed, marked seen, and handled like any channel message. When IDLE isn't available it
  polls every CHANNEL_EMAIL_POLL_S seconds instead.
- Who may write (both checks apply):
  1. CHANNEL_EMAIL_ALLOWED_SENDERS, the server allowlist: addresses, "@domain" entries, or "*" for anyone. Empty
     means nobody: every message is dropped without a reply.
  2. The sender's domain must authenticate: the receiving server's Authentication-Results header must show
     dmarc=pass, or dkim=pass for the From domain. A forged From can't link an address or reach anyone's agents.
     CHANNEL_EMAIL_REQUIRE_AUTH=false turns this off (for a test mailbox only).
  Then, as on every channel, only an address linked to a Checkme account (with "link CODE") reaches agents.
- Address: the sender's email address, lowercased.
- Replies stay in the sender's thread (Re: subject, In-Reply-To, References). They're sent as plain text with an
  HTML part. Approvals are "reply YES or NO", and files the agent attaches go out as links. Quoted text below the
  reply is cut off before the agent reads a message."""

from __future__ import annotations

import asyncio
import email
import email.policy
import email.utils
import html
import imaplib
import logging
import re
import smtplib
import socket
import ssl
import time
import uuid
from email.message import EmailMessage

from app.channels.provider import Inbound, SendError
from app.channels.registry import Capabilities, Channel, register
from app.config import get_settings

log = logging.getLogger(__name__)

IDLE_REFRESH_S = 29 * 60
TEXT_MAX = 20000
BODY_MAX = 8000
_MEM_TTL_S = 15 * 60
_QUOTE_HEAD = re.compile(r"^(On .{4,200} wrote:|-{2,} ?Original Message ?-{2,}|From: .+|Sent from my .+)\s*$", re.I)


def parse_allowlist(raw: str) -> list[str]:
    return [x.strip().lower() for x in re.split(r"[,\s;]+", raw or "") if x.strip()]


def allowed(sender: str, rules: list[str]) -> bool:
    """Empty rules deny everyone; "*" allows anyone; "@domain" a whole domain; else an exact address."""
    sender = (sender or "").strip().lower()
    if not sender or not rules:
        return False
    domain = sender.rsplit("@", 1)[-1]
    return any(r == "*" or r == sender or (r.startswith("@") and r[1:] == domain) for r in rules)


def authenticated(msg: email.message.Message, sender: str) -> bool:
    """DMARC pass, or a DKIM pass whose signing domain is the From domain (or its parent), per Authentication-Results."""
    domain = sender.rsplit("@", 1)[-1].lower()
    for header in msg.get_all("Authentication-Results") or []:
        h = str(header).lower()
        if re.search(r"\bdmarc=pass\b", h):
            return True
        for m in re.finditer(r"\bdkim=pass\b[^;]*?header\.(?:d|i)=@?([a-z0-9.-]+)", h):
            d = m.group(1)
            if domain == d or domain.endswith("." + d):
                return True
    return False


def strip_quoted(text: str) -> str:
    """The new part of a reply: everything above the first quoted line or "On … wrote:" header."""
    out = []
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        if line.startswith(">") or _QUOTE_HEAD.match(line.strip()):
            break
        out.append(line)
    body = "\n".join(out).strip()
    sig = body.rfind("\n-- \n")
    return (body[:sig] if sig != -1 else body).strip()


def _html_to_text(value: str) -> str:
    value = re.sub(r"(?is)<(script|style).*?</\1>", "", value)
    value = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", value)
    return html.unescape(re.sub(r"<[^>]+>", "", value))


class MailChannel(Channel):
    id = "email"
    label = "Email"
    capabilities = Capabilities(buttons=False, media=False, threads=True, text_max=TEXT_MAX, markup="markdown")

    def __init__(self, settings=None):
        self._s = settings
        self._threads: dict[str, dict] = {}  # address -> {"message_id", "subject", "references"}
        self._files: dict[str, tuple[float, bytes, str]] = {}  # in-memory attachments until handled

    @property
    def s(self):
        return self._s or get_settings()

    # ---- config ----
    def enabled(self) -> bool:
        s = self.s
        return bool(s.channel_email_address and s.channel_email_password and s.channel_email_imap_host and s.channel_email_smtp_host)

    def rules(self) -> list[str]:
        return parse_allowlist(self.s.channel_email_allowed_senders)

    def format(self, md: str) -> str:
        return (md or "").strip()

    # ---- inbound ----
    def parse_raw(self, raw: bytes) -> list[Inbound]:
        """One RFC 822 message -> at most one Inbound, after the allowlist and sender-authentication checks."""
        try:
            msg = email.message_from_bytes(raw, policy=email.policy.default)
        except Exception:  # noqa: BLE001
            return []
        name, sender = email.utils.parseaddr(str(msg.get("From") or ""))
        sender = sender.strip().lower()
        ours = str(self.s.channel_email_address or "").lower()
        if not sender or "@" not in sender or sender == ours:
            return []
        if (msg.get("Auto-Submitted") or "no").lower() != "no" or msg.get("List-Id") or (msg.get("Precedence") or "").lower() in {"bulk", "list", "junk"}:
            return []  # auto-replies, mailing lists: never answered (avoids mail loops)
        if not allowed(sender, self.rules()):
            log.info("email from a sender outside CHANNEL_EMAIL_ALLOWED_SENDERS dropped")
            return []
        if self.s.channel_email_require_auth and not authenticated(msg, sender):
            log.info("email whose sender didn't pass DKIM/DMARC dropped")
            return []
        mid = str(msg.get("Message-ID") or "").strip() or f"<{uuid.uuid4().hex}@checkme>"
        subject = str(msg.get("Subject") or "").strip()
        refs = " ".join(x for x in (str(msg.get("References") or "").strip(), mid) if x)[-900:]
        self._threads[sender] = {"message_id": mid, "subject": subject, "references": refs}
        text = ""
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is not None:
            try:
                content = part.get_content()
            except Exception:  # noqa: BLE001
                content = ""
            text = _html_to_text(content) if part.get_content_type() == "text/html" else str(content)
        body = strip_quoted(text)[:BODY_MAX]
        link = re.search(r"\blink\s+([A-Z0-9]{6})\b", f"{subject}\n{body}", re.I)
        base = {"message_id": mid[:150], "address": sender, "channel": self.id, "name": (name or "")[:120], "raw_type": "email"}
        if link and len(body) < 200:
            return [Inbound(kind="text", text=f"link {link.group(1).upper()}", **base)]
        if not body and subject and not re.match(r"(?i)^(re|fwd?):", subject):
            body = subject
        attachments = [p for p in msg.iter_attachments() if p.get_filename()]
        limit = get_settings().attachment_max_bytes
        if attachments:
            att = attachments[0]
            data = att.get_payload(decode=True) or b""
            if 0 < len(data) <= limit:
                key = f"mem:{uuid.uuid4().hex}"
                self._gc()
                self._files[key] = (time.monotonic(), data, att.get_content_type())
                mime = att.get_content_type()
                kind = "audio" if mime.startswith("audio/") else "image" if mime.startswith("image/") else "document"
                return [Inbound(kind=kind, text=body, media_id=key, mime_type=mime, filename=str(att.get_filename())[:180], **base)]
        return [Inbound(kind="text", text=body, **base)]

    def _gc(self) -> None:
        now = time.monotonic()
        for k in [k for k, (at, *_) in self._files.items() if now - at > _MEM_TTL_S]:
            self._files.pop(k, None)

    async def download(self, media_id: str) -> tuple[bytes, str]:
        item = self._files.pop(str(media_id or ""), None)
        if item is None:
            raise SendError("That attachment is no longer available; send it again")
        return item[1], item[2]

    # ---- outbound ----
    def build(self, address: str, part: dict) -> EmailMessage:
        thread = self._threads.get(address) or {}
        msg = EmailMessage()
        msg["From"] = email.utils.formataddr(("Checkme", str(self.s.channel_email_address)))
        msg["To"] = address
        subject = thread.get("subject") or "Checkme"
        msg["Subject"] = subject if re.match(r"(?i)^re:", subject) else f"Re: {subject}"
        msg["Message-ID"] = email.utils.make_msgid(domain=str(self.s.channel_email_address).rsplit("@", 1)[-1])
        msg["Date"] = email.utils.formatdate(localtime=False)
        msg["Auto-Submitted"] = "auto-replied"
        if thread.get("message_id"):
            msg["In-Reply-To"] = thread["message_id"]
            msg["References"] = thread.get("references") or thread["message_id"]
        kind = part.get("type")
        if kind == "buttons":
            text = self.buttons_as_text(part)
        elif kind == "media":
            text = f"{part.get('filename') or 'File'}: {part['url']}"
        else:
            text = str(part.get("text") or "")
        msg.set_content(text)
        safe = html.escape(text).replace("\n", "<br>")
        msg.add_alternative(f'<div style="font-family:system-ui,sans-serif;font-size:14px;line-height:1.5">{safe}</div>', subtype="html")
        return msg

    async def send(self, address: str, part: dict) -> str:
        msg = self.build(address, part)
        await asyncio.to_thread(self._smtp_send, msg)
        return str(msg["Message-ID"])

    def _smtp_send(self, msg: EmailMessage) -> None:
        s = self.s
        try:
            if int(s.channel_email_smtp_port) == 465:
                server = smtplib.SMTP_SSL(s.channel_email_smtp_host, 465, timeout=30, context=ssl.create_default_context())
            else:
                server = smtplib.SMTP(s.channel_email_smtp_host, int(s.channel_email_smtp_port), timeout=30)
                server.starttls(context=ssl.create_default_context())
            with server:
                server.login(s.channel_email_username or s.channel_email_address, s.channel_email_password)
                server.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            raise SendError(f"Email send failed: {type(exc).__name__}") from exc

    def link_info(self, code: str) -> dict:
        to = str(self.s.channel_email_address or "")
        deep = f"mailto:{to}?subject=link%20{code}" if to else ""
        return {"message": f"link {code}", "deep_link": deep,
                "instructions": f"From the address you want to use, email {to or 'the Checkme mailbox'} with the subject below."}

    def describe(self) -> dict:
        d = super().describe()
        d["address"] = str(self.s.channel_email_address or "") if self.enabled() else ""
        return d

    # ---- IMAP worker ----
    def _connect(self) -> imaplib.IMAP4_SSL:
        s = self.s
        imap = imaplib.IMAP4_SSL(s.channel_email_imap_host, int(s.channel_email_imap_port), ssl_context=ssl.create_default_context(), timeout=60)
        imap.login(s.channel_email_username or s.channel_email_address, s.channel_email_password)
        imap.select("INBOX")
        return imap

    def fetch_unseen(self, imap) -> list[bytes]:
        """Unseen messages, oldest first, marked seen as they're read (at most 25 per pass)."""
        typ, data = imap.uid("search", None, "UNSEEN")
        if typ != "OK" or not data or not data[0]:
            return []
        out = []
        for uid in data[0].split()[:25]:
            typ, parts = imap.uid("fetch", uid, "(RFC822)")
            if typ == "OK":
                raw = next((p[1] for p in parts if isinstance(p, tuple) and len(p) > 1), None)
                if raw:
                    out.append(raw)
            imap.uid("store", uid, "+FLAGS", "(\\Seen)")
        return out

    @staticmethod
    def idle(imap, timeout_s: float) -> bool:
        """IMAP IDLE (RFC 2177) until the server reports new mail or ``timeout_s`` passes. True when mail arrived."""
        if b"IDLE" not in b" ".join(c.encode() if isinstance(c, str) else c for c in (imap.capabilities or ())):
            return False
        tag = imap._new_tag()
        imap.send(tag + b" IDLE\r\n")
        if not imap.readline().startswith(b"+"):
            return False
        sock = imap.socket()
        sock.settimeout(timeout_s)
        arrived = False
        try:
            while True:
                line = imap.readline()
                if not line:
                    break
                if b"EXISTS" in line or b"RECENT" in line:
                    arrived = True
                    break
        except (socket.timeout, TimeoutError):
            pass
        finally:
            sock.settimeout(60)
            imap.send(b"DONE\r\n")
            while True:  # read up to the tagged completion of IDLE
                line = imap.readline()
                if not line or line.startswith(tag):
                    break
        return arrived

    def _loop_once(self) -> list[bytes]:
        """Blocking: connect, drain unseen mail, then IDLE (or sleep) once and drain again."""
        imap = self._connect()
        try:
            raws = self.fetch_unseen(imap)
            if raws:
                return raws
            if not self.idle(imap, IDLE_REFRESH_S):
                time.sleep(max(15, int(self.s.channel_email_poll_s)))
            return self.fetch_unseen(imap)
        finally:
            try:
                imap.logout()
            except Exception:  # noqa: BLE001
                pass

    async def worker(self, session_factory=None) -> None:
        """Runs forever in the worker process: each new message is claimed (dedupe on Message-ID) and handled."""
        from app.channels import service

        if session_factory is None:
            from app.db import SessionLocal

            session_factory = SessionLocal
        backoff = 5
        while True:
            if not self.enabled():
                await asyncio.sleep(300)
                continue
            try:
                raws = await asyncio.to_thread(self._loop_once)
                backoff = 5
            except (imaplib.IMAP4.error, OSError, ssl.SSLError) as exc:
                log.warning("email channel IMAP error: %s", type(exc).__name__)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 600)
                continue
            for raw in raws:
                for msg in self.parse_raw(raw):
                    async with session_factory() as db:
                        fresh = await service.claim_message(db, msg.message_id, self.id)
                        await db.commit()
                    if fresh:
                        await service.handle_inbound(msg, session_factory)


CHANNEL = register(MailChannel())


async def start_email_channel():
    return asyncio.create_task(CHANNEL.worker(), name="email-channel")
