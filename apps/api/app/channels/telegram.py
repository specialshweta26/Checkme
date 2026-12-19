"""Telegram on the channel registry: one shared Checkme bot (Bot API, webhook mode).

- Inbound: Telegram posts updates to /api/channels/telegram/webhook with the X-Telegram-Bot-Api-Secret-Token header
  set to TELEGRAM_WEBHOOK_SECRET (checked in constant time). Only private chats with the bot are accepted.
- Address: the Telegram user id. In a private chat it is also the chat id we send to.
- Linking: the settings page gives a t.me/<bot>?start=<CODE> link, which arrives as "/start CODE"; typing
  "link CODE" works too.
- Approvals and options are inline-keyboard buttons whose callback_data is the shared button id (under 64 bytes).
- Replies use Telegram's HTML parse mode. If Telegram can't parse a part, it is re-sent as plain text."""

from __future__ import annotations

import hmac
import html
import logging
import re

import httpx

from app.channels.formatting import to_telegram_html
from app.channels.provider import Inbound, SendError
from app.channels.registry import Capabilities, Channel, register
from app.config import get_settings

log = logging.getLogger(__name__)

API = "https://api.telegram.org"
TEXT_MAX = 4096
CAPTION_MAX = 1024
WEBHOOK_PATH = "/api/channels/telegram/webhook"
_TAG = re.compile(r"<[^>]+>")


def plain(html_text: str) -> str:
    return html.unescape(_TAG.sub("", html_text or ""))


class TelegramChannel(Channel):
    id = "telegram"
    label = "Telegram"
    capabilities = Capabilities(buttons=True, media=True, voice=True, typing=True, text_max=TEXT_MAX, markup="html")

    def __init__(self, settings=None, transport: httpx.AsyncBaseTransport | None = None):
        self._s = settings
        self._transport = transport
        self._username = ""

    @property
    def s(self):
        return self._s or get_settings()

    # ---- config ----
    def enabled(self) -> bool:
        return bool(self.s.telegram_bot_token and self.s.telegram_webhook_secret)

    def format(self, md: str) -> str:
        return to_telegram_html(md)

    def webhook_url(self) -> str:
        return str(self.s.public_web_url or "").rstrip("/") + WEBHOOK_PATH

    def _url(self, method: str) -> str:
        return f"{API}/bot{self.s.telegram_bot_token}/{method}"

    def _client(self, timeout: float = 20) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=self._transport)

    async def call(self, method: str, payload: dict | None = None) -> dict:
        """POST one Bot API method. Raises SendError (never with the token in it) on failure."""
        try:
            async with self._client() as client:
                resp = await client.post(self._url(method), json=payload or {})
        except httpx.HTTPError as exc:
            raise SendError(f"Telegram {method} failed: {type(exc).__name__}") from exc
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code >= 400 or not data.get("ok"):
            desc = str(data.get("description") or "")[:120]
            raise SendError(f"Telegram {method} failed: HTTP {resp.status_code} {desc}".strip())
        return data.get("result") if isinstance(data.get("result"), (dict, list)) else {"value": data.get("result")}

    # ---- inbound ----
    def verify(self, header: str | None) -> bool:
        secret = str(self.s.telegram_webhook_secret or "")
        return bool(secret and header) and hmac.compare_digest(secret.encode(), str(header).encode())

    def parse_inbound(self, update: dict) -> list[Inbound]:
        if not isinstance(update, dict):
            return []
        uid = str(update.get("update_id") or "")
        cb = update.get("callback_query")
        if isinstance(cb, dict):
            sender = cb.get("from") or {}
            chat = ((cb.get("message") or {}).get("chat")) or {}
            if not sender.get("id") or (chat and chat.get("type") != "private"):
                return []
            return [
                Inbound(
                    message_id=f"cb{cb.get('id') or uid}", address=str(sender["id"]), kind="button", channel=self.id,
                    button_id=str(cb.get("data") or ""), name=_name(sender), extra={"callback_id": str(cb.get("id") or "")},
                )
            ]
        m = update.get("message")
        if not isinstance(m, dict):
            return []  # edits, channel posts, group events: not handled
        chat = m.get("chat") or {}
        sender = m.get("from") or {}
        if chat.get("type") != "private" or not sender.get("id") or sender.get("is_bot"):
            return []
        base = {
            "message_id": f"m{chat.get('id')}:{m.get('message_id') or uid}", "address": str(sender["id"]), "channel": self.id,
            "name": _name(sender), "timestamp": int(m.get("date") or 0),
        }
        text = str(m.get("text") or "")
        caption = str(m.get("caption") or "")
        start = re.fullmatch(r"/start(?:@\w+)?\s+([A-Za-z0-9]{4,12})", text.strip())
        if start:
            return [Inbound(kind="text", text=f"link {start.group(1)}", raw_type="start", **base)]
        if m.get("voice") or m.get("audio"):
            media = m.get("voice") or m.get("audio")
            return [Inbound(kind="audio", media_id=str(media.get("file_id") or ""), mime_type=str(media.get("mime_type") or "audio/ogg"),
                            text=caption, raw_type="voice", extra={"size": media.get("file_size")}, **base)]
        if m.get("photo"):
            best = max(m["photo"], key=lambda p: int(p.get("file_size") or 0) or int(p.get("width") or 0))
            return [Inbound(kind="image", media_id=str(best.get("file_id") or ""), mime_type="image/jpeg", text=caption,
                            raw_type="photo", extra={"size": best.get("file_size")}, **base)]
        if m.get("document"):
            doc = m["document"]
            return [Inbound(kind="document", media_id=str(doc.get("file_id") or ""), mime_type=str(doc.get("mime_type") or ""),
                            filename=str(doc.get("file_name") or ""), text=caption, raw_type="document",
                            extra={"size": doc.get("file_size")}, **base)]
        if text:
            return [Inbound(kind="text", text=text, raw_type="text", **base)]
        return [Inbound(kind="other", raw_type="other", **base)]

    # ---- outbound ----
    async def send(self, address: str, part: dict) -> str:
        kind = part.get("type")
        if kind == "buttons":
            rows = [[{"text": str(title)[:60], "callback_data": str(bid)[:64]}] for bid, title in (part.get("buttons") or [])[:8]]
            return await self._text(address, str(part.get("text") or ""), {"inline_keyboard": rows})
        if kind == "media":
            method, field = ("sendPhoto", "photo") if part.get("kind") == "image" else ("sendDocument", "document")
            payload = {"chat_id": address, field: part["url"]}
            caption = str(part.get("caption") or part.get("filename") or "")
            if caption:
                payload["caption"] = caption[:CAPTION_MAX]
            res = await self.call(method, payload)
            return str(res.get("message_id") or "")
        return await self._text(address, str(part.get("text") or ""))

    async def _text(self, chat_id: str, text: str, markup: dict | None = None) -> str:
        payload: dict = {"chat_id": chat_id, "text": text[:TEXT_MAX], "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}
        if markup:
            payload["reply_markup"] = markup
        try:
            res = await self.call("sendMessage", payload)
        except SendError as exc:
            if "parse" not in str(exc).lower() and "entit" not in str(exc).lower():
                raise
            payload.pop("parse_mode")
            payload["text"] = plain(text)[:TEXT_MAX]
            res = await self.call("sendMessage", payload)
        return str(res.get("message_id") or "")

    async def answer_callback(self, callback_id: str) -> None:
        """Stops the spinner on a pressed button. Best effort."""
        if not callback_id:
            return
        try:
            await self.call("answerCallbackQuery", {"callback_query_id": callback_id})
        except SendError as exc:
            log.info("telegram answerCallbackQuery failed: %s", exc)

    async def typing(self, chat_id: str) -> None:
        try:
            await self.call("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        except SendError:
            pass

    async def download(self, media_id: str) -> tuple[bytes, str]:
        limit = get_settings().attachment_max_bytes
        info = await self.call("getFile", {"file_id": media_id})
        path = str(info.get("file_path") or "")
        if not path:
            raise SendError("Telegram file has no download path (files over 20 MB can't be fetched by bots)")
        if int(info.get("file_size") or 0) > limit:
            raise SendError("That file is larger than the 25 MB limit")
        try:
            async with self._client(60) as client:
                resp = await client.get(f"{API}/file/bot{self.s.telegram_bot_token}/{path}")
        except httpx.HTTPError as exc:
            raise SendError(f"Telegram download failed: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise SendError(f"Telegram download failed: HTTP {resp.status_code}")
        if len(resp.content) > limit:
            raise SendError("That file is larger than the 25 MB limit")
        return resp.content, str(resp.headers.get("content-type") or "application/octet-stream").split(";")[0]

    # ---- linking and setup ----
    async def username(self) -> str:
        if self.s.telegram_bot_username:
            return str(self.s.telegram_bot_username).lstrip("@")
        if not self._username and self.enabled():
            try:
                self._username = str((await self.call("getMe")).get("username") or "")
            except SendError as exc:
                log.info("telegram getMe failed: %s", exc)
        return self._username

    def link_info(self, code: str) -> dict:
        user = str(self.s.telegram_bot_username or self._username or "").lstrip("@")
        deep = f"https://t.me/{user}?start={code}" if user else ""
        who = f"@{user}" if user else "the Checkme bot"
        return {"message": f"link {code}", "deep_link": deep, "instructions": f"Open {who} on Telegram and press Start, or send “link {code}”."}

    async def startup(self) -> None:
        """Register the webhook (idempotent) and learn the bot's username for deep links."""
        if not self.enabled() or not str(self.s.public_web_url or "").startswith("https://"):
            return
        await self.username()
        try:
            await self.call(
                "setWebhook",
                {"url": self.webhook_url(), "secret_token": self.s.telegram_webhook_secret,
                 "allowed_updates": ["message", "callback_query"], "max_connections": 20},
            )
            await self.call("setMyCommands", {"commands": [
                {"command": "help", "description": "What I can do"},
                {"command": "agents", "description": "List your agents"},
                {"command": "use", "description": "Talk to one agent: /use name"},
                {"command": "new", "description": "Start a fresh conversation"},
                {"command": "stop", "description": "Stop what the agent is doing"},
            ]})
            log.info("telegram webhook registered")
        except SendError as exc:
            log.warning("telegram webhook registration failed: %s", exc)


def _name(user: dict) -> str:
    return " ".join(x for x in (str(user.get("first_name") or ""), str(user.get("last_name") or "")) if x).strip()[:120] or str(
        user.get("username") or ""
    )[:120]


CHANNEL = register(TelegramChannel())
