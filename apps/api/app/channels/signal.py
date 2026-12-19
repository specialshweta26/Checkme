"""Signal on the channel registry, through a signal-cli-rest-api (github.com/bbernhard/signal-cli-rest-api) that the
operator hosts and registers to a Signal number. Checkme never runs or registers Signal itself. With no
SIGNAL_API_URL, the channel stays off.

- Inbound: a worker polls GET /v1/receive/<number> (the API must run in "normal" or "native" mode; "json-rpc" mode
  has no receive endpoint). Direct messages only: group messages, receipts, typing events and sync messages are
  ignored.
- Address: the sender's number in E.164, or their Signal UUID when they hide their number.
- Outbound: POST /v2/send with styled text (bold, italic, strikethrough, monospace). There are no buttons, so
  approvals are "reply YES or NO". Files the agent attaches go out as links.
- SIGNAL_API_TOKEN is optional: it's sent as a bearer token, for an API behind an authenticating proxy."""

from __future__ import annotations

import asyncio
import logging
import re

import httpx

from app.channels.provider import Inbound, SendError, e164
from app.channels.registry import Capabilities, Channel, register
from app.config import get_settings

log = logging.getLogger(__name__)

TEXT_MAX = 4000
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def to_signal(md: str) -> str:
    """Signal's styled text understands **bold**, *italic*, ~strike~ and `mono`; headings become bold lines."""
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", r"**\1**", md or "")
    text = re.sub(r"!?\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", text)
    text = re.sub(r"~~(.+?)~~", r"~\1~", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


class SignalChannel(Channel):
    id = "signal"
    label = "Signal"
    capabilities = Capabilities(buttons=False, media=False, voice=True, text_max=TEXT_MAX, markup="markdown")

    def __init__(self, settings=None, transport: httpx.AsyncBaseTransport | None = None):
        self._s = settings
        self._transport = transport

    @property
    def s(self):
        return self._s or get_settings()

    def enabled(self) -> bool:
        url = str(self.s.signal_api_url or "")
        return bool(url.startswith(("http://", "https://")) and e164(self.s.signal_number))

    def format(self, md: str) -> str:
        return to_signal(md)

    @property
    def base(self) -> str:
        return str(self.s.signal_api_url).rstrip("/")

    @property
    def number(self) -> str:
        return e164(self.s.signal_number)

    def _headers(self) -> dict:
        tok = str(self.s.signal_api_token or "")
        return {"Authorization": f"Bearer {tok}"} if tok else {}

    def _client(self, timeout: float = 30) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=self._transport, headers=self._headers())

    # ---- inbound ----
    def parse_inbound(self, item: dict) -> list[Inbound]:
        env = (item or {}).get("envelope") if isinstance(item, dict) else None
        if not isinstance(env, dict):
            return []
        dm = env.get("dataMessage")
        if not isinstance(dm, dict) or dm.get("groupInfo") or dm.get("groupV2"):
            return []
        number = e164(str(env.get("sourceNumber") or env.get("source") or ""))
        uid = str(env.get("sourceUuid") or "").lower()
        address = number or (uid if _UUID.match(uid) else "")
        if not address or address == self.number:
            return []
        ts = int(dm.get("timestamp") or env.get("timestamp") or 0)
        base = {"message_id": f"{address}:{ts}", "address": address, "channel": self.id,
                "name": str(env.get("sourceName") or "")[:120], "timestamp": ts // 1000 if ts else 0}
        text = str(dm.get("message") or "")
        atts = [a for a in dm.get("attachments") or [] if isinstance(a, dict) and a.get("id")]
        if atts:
            a = atts[0]
            mime = str(a.get("contentType") or "")
            kind = "audio" if mime.startswith("audio/") else "image" if mime.startswith("image/") else "document"
            return [Inbound(kind=kind, text=text, media_id=str(a["id"]), mime_type=mime, filename=str(a.get("filename") or ""), **base)]
        return [Inbound(kind="text", text=text, **base)] if text else []

    async def receive(self) -> list[dict]:
        try:
            async with self._client(40) as client:
                resp = await client.get(f"{self.base}/v1/receive/{self.number}", params={"timeout": 20})
        except httpx.HTTPError as exc:
            raise SendError(f"Signal receive failed: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise SendError(f"Signal receive failed: HTTP {resp.status_code}")
        data = resp.json()
        return data if isinstance(data, list) else []

    async def download(self, media_id: str) -> tuple[bytes, str]:
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", str(media_id or "")):
            raise SendError("Unexpected Signal attachment id")
        limit = get_settings().attachment_max_bytes
        try:
            async with self._client(60) as client:
                resp = await client.get(f"{self.base}/v1/attachments/{media_id}")
        except httpx.HTTPError as exc:
            raise SendError(f"Signal download failed: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise SendError(f"Signal download failed: HTTP {resp.status_code}")
        if len(resp.content) > limit:
            raise SendError("That file is larger than the 25 MB limit")
        return resp.content, str(resp.headers.get("content-type") or "application/octet-stream").split(";")[0]

    # ---- outbound ----
    async def send(self, address: str, part: dict) -> str:
        kind = part.get("type")
        if kind == "buttons":
            text = self.buttons_as_text(part)
        elif kind == "media":
            text = f"{part.get('filename') or 'File'}: {part['url']}"
        else:
            text = str(part.get("text") or "")
        body = {"number": self.number, "recipients": [address], "message": text[:TEXT_MAX], "text_mode": "styled"}
        try:
            async with self._client() as client:
                resp = await client.post(f"{self.base}/v2/send", json=body)
        except httpx.HTTPError as exc:
            raise SendError(f"Signal send failed: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise SendError(f"Signal send failed: HTTP {resp.status_code}")
        try:
            return str((resp.json() or {}).get("timestamp") or "")
        except ValueError:
            return ""

    def link_info(self, code: str) -> dict:
        return {"message": f"link {code}", "deep_link": f"https://signal.me/#p/{self.number}" if self.number else "",
                "instructions": f"Send the message below on Signal to {self.number or 'the Checkme Signal number'}."}

    # ---- worker ----
    async def worker(self, session_factory=None) -> None:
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
                items = await self.receive()
                backoff = 5
            except (SendError, ValueError) as exc:
                log.warning("signal receive: %s", exc)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 600)
                continue
            for item in items:
                for msg in self.parse_inbound(item):
                    async with session_factory() as db:
                        fresh = await service.claim_message(db, msg.message_id, self.id)
                        await db.commit()
                    if fresh:
                        await service.handle_inbound(msg, session_factory)
            if not items:
                await asyncio.sleep(1)


CHANNEL = register(SignalChannel())


async def start_signal_channel():
    return asyncio.create_task(CHANNEL.worker(), name="signal-channel")
