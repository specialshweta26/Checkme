"""WhatsApp on the channel registry. The two backends (Twilio, Meta) stay in provider.py, unchanged."""

from __future__ import annotations

from app.channels.provider import get_provider
from app.channels.registry import Capabilities, Channel, register
from app.config import get_settings


class WhatsAppChannel(Channel):
    id = "whatsapp"
    label = "WhatsApp"
    setup_doc = "docs/WHATSAPP.md"

    @property
    def capabilities(self) -> Capabilities:  # type: ignore[override]
        return Capabilities(
            buttons=True, media=True, voice=True, window_hours=24,
            text_max=int(getattr(get_provider(), "text_max", 0) or 4096), markup="whatsapp",
        )

    def enabled(self) -> bool:
        return get_provider().enabled()

    async def send(self, address: str, part: dict) -> str:
        p = get_provider()
        kind = part.get("type")
        if kind == "buttons":
            return await p.send_buttons(address, part["text"], [tuple(b) for b in part.get("buttons") or []])
        if kind == "media":
            return await p.send_media(address, part["url"], part.get("kind") or "document", part.get("caption") or "", part.get("filename") or "")
        return await p.send_text(address, part.get("text") or "")

    async def download(self, media_id: str) -> tuple[bytes, str]:
        return await get_provider().download_media(media_id)

    async def notify_closed_window(self, address: str, summary: str) -> None:
        p = get_provider()
        fn = getattr(p, "notify_template", None)
        template = (fn() if callable(fn) else get_settings().whatsapp_template_notify).strip()
        if template:
            await p.send_template(address, template, get_settings().whatsapp_template_lang, [summary])

    def business_number(self) -> str:
        from app.channels.provider import e164

        fn = getattr(get_provider(), "business_number", None)
        return (fn() if callable(fn) else "") or e164(get_settings().whatsapp_business_number)

    def link_info(self, code: str) -> dict:
        digits = "".join(ch for ch in self.business_number() if ch.isdigit())
        deep = f"https://wa.me/{digits}?text=link%20{code}" if digits else ""
        return {"message": f"link {code}", "deep_link": deep, "instructions": f"Send “link {code}” to the Checkme WhatsApp number."}


CHANNEL = register(WhatsAppChannel())
