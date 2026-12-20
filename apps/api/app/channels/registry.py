"""Channel registry: one send/listen contract for every messaging platform (docs/CHANNELS.md).

A channel adapter declares what the platform can do (``Capabilities``) and implements four things:

- ``enabled()``: the server has the settings it needs;
- ``verify(...)`` / ``parse_inbound(...)``: used by the channel's webhook route (or worker) to accept a message;
- ``send(address, part)``: send one outgoing part ({"type": "text" | "buttons" | "media", ...}).

Everything else (linking a user with a code, routing to an agent, approvals, progress updates, the default channel
for proactive messages) lives once in ``service.py`` and works the same for every channel."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from app.channels.formatting import LIMIT, to_whatsapp
from app.channels.provider import Inbound, SendError


@dataclass(frozen=True)
class Capabilities:
    buttons: bool = False  # tappable choices (approvals, options); otherwise "reply YES / NO" text
    media: bool = False  # can send files and images by URL
    voice: bool = False  # inbound voice notes are transcribed
    typing: bool = False  # can show "typing…"
    threads: bool = False  # replies can stay in a thread
    reactions: bool = False
    window_hours: int = 0  # >0: free-form sends only within N hours of the user's last message (WhatsApp: 24)
    text_max: int = LIMIT
    markup: str = "markdown"  # how replies are formatted: whatsapp | markdown | slack | html | plain


class Channel:
    """Base adapter. Subclasses set ``id``, ``label``, ``capabilities`` and implement ``enabled`` and ``send``."""

    id = ""
    label = ""
    capabilities = Capabilities()
    setup_doc = "docs/CHANNELS.md"
    # Every inbound expects an answer (Discord shows "thinking…" until one comes), so unknown senders are not throttled.
    always_answer = False

    def enabled(self) -> bool:  # pragma: no cover - every adapter overrides
        return False

    def format(self, md: str) -> str:
        """Markdown the agent wrote -> what the platform renders."""
        if self.capabilities.markup == "whatsapp":
            return to_whatsapp(md)
        if self.capabilities.markup == "plain":
            return to_whatsapp(md).replace("*", "").replace("_", "")
        return (md or "").strip()

    async def send(self, address: str, part: dict) -> str:  # pragma: no cover
        raise SendError(f"{self.label} can't send messages")

    @staticmethod
    def buttons_as_text(part: dict) -> str:
        """For a platform without buttons: approvals become "reply YES / NO", options a numbered list.
        service.route_message understands those replies."""
        buttons = [tuple(b) for b in part.get("buttons") or []]
        body = str(part.get("text") or "")
        ids = [str(b[0]) for b in buttons]
        if len(ids) == 2 and ids[0].startswith("wa:ap:") and ids[1].startswith("wa:dn:"):
            return f"{body}\n\nReply YES to approve or NO to deny."
        options = "\n".join(f"{i}. {title}" for i, (_, title) in enumerate(buttons, 1))
        return f"{body}\n\n{options}\n\nReply with a number or the option." if options else body

    async def download(self, media_id: str) -> tuple[bytes, str]:
        raise SendError(f"{self.label} files can't be downloaded")

    async def notify_closed_window(self, address: str, summary: str) -> None:
        """Outside the platform's reply window: nudge the user (WhatsApp sends an approved template)."""

    def link_info(self, code: str) -> dict:
        """What the settings page shows next to a link code: how to send it and a deep link if there is one."""
        return {"message": f"link {code}", "deep_link": "", "instructions": f"Send “link {code}” to the Checkme bot on {self.label}."}

    def describe(self) -> dict:
        return {"id": self.id, "label": self.label, "enabled": self.enabled(), "capabilities": asdict(self.capabilities)}


_channels: dict[str, Channel] = {}


def register(channel: Channel) -> Channel:
    _channels[channel.id] = channel
    return channel


def unregister(channel_id: str) -> None:
    """Tests remove a fake channel again."""
    _channels.pop(channel_id, None)


def get(channel_id: str) -> Channel | None:
    _load()
    return _channels.get(str(channel_id or ""))


# Display order of the built-in channels. Registration order can't be relied on: main.py imports the mail and Signal
# workers before anything calls _load(), so those two would otherwise come first. Unknown ids (tests, new adapters)
# follow in registration order.
ORDER = ("whatsapp", "telegram", "slack", "discord", "email", "teams", "signal")


def all_channels() -> list[Channel]:
    _load()
    rank = {cid: i for i, cid in enumerate(ORDER)}
    return sorted(_channels.values(), key=lambda c: rank.get(c.id, len(ORDER)))


def ids() -> list[str]:
    return [c.id for c in all_channels()]


_loaded = False


def _load() -> None:
    """Built-in adapters register on first use (avoids import cycles with service.py)."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    from app.channels import whatsapp  # noqa: F401  (display order is ORDER, not this)
    from app.channels import telegram  # noqa: F401
    from app.channels import slack  # noqa: F401
    from app.channels import discord  # noqa: F401
    from app.channels import mail  # noqa: F401
    from app.channels import teams  # noqa: F401
    from app.channels import signal  # noqa: F401


async def startup() -> None:
    """Run each enabled adapter's optional ``startup()`` once (webhook registration and the like). Never raises."""
    import logging

    for c in all_channels():
        fn = getattr(c, "startup", None)
        if fn is None or not c.enabled():
            continue
        try:
            await fn()
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning("channel %s startup failed: %s", c.id, type(exc).__name__)


__all__ = ["Capabilities", "Channel", "Inbound", "SendError", "register", "unregister", "get", "all_channels", "ids"]
