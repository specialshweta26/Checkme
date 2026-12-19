"""Discord on the channel registry, over Discord's HTTP interactions (no Gateway connection to keep open).

- Inbound: Discord posts interactions to /api/channels/discord/interactions, signed with Ed25519
  (X-Signature-Ed25519 over timestamp + body, checked with DISCORD_PUBLIC_KEY). The user talks with slash commands:
  /ask (with an optional file), /link, /agents, /use, /new, /stop, /help. Buttons arrive as message components.
  These commands work in a DM with the bot, or anywhere once the app is installed to the user's account. In a server
  channel the bot only answers privately, and points people to a DM.
- Each interaction is acknowledged at once (deferred). Replies go to the interaction's follow-up webhook while its
  token is fresh (15 minutes), and after that to a DM from the bot.
- Address: the Discord user id. Replies are Discord markdown. Approvals and options are buttons."""

from __future__ import annotations

import logging
import time

import httpx

from app.channels.provider import Inbound, SendError
from app.channels.registry import Capabilities, Channel, register
from app.config import get_settings

log = logging.getLogger(__name__)

API = "https://discord.com/api/v10"
TEXT_MAX = 2000
TOKEN_TTL_S = 14 * 60  # interaction tokens last 15 minutes
EPHEMERAL = 64
_CDN = ("https://cdn.discordapp.com/", "https://media.discordapp.net/")

# interaction types
PING, COMMAND, COMPONENT = 1, 2, 3
# response types
PONG, MESSAGE, DEFERRED_MESSAGE, DEFERRED_UPDATE = 1, 4, 5, 6

COMMANDS = [
    {"name": "ask", "description": "Ask your Checkme agents", "options": [
        {"type": 3, "name": "message", "description": "What you want done", "required": True},
        {"type": 11, "name": "file", "description": "A file or photo to include", "required": False},
    ]},
    {"name": "link", "description": "Connect your Checkme account", "options": [
        {"type": 3, "name": "code", "description": "The code from Checkme → Connectors", "required": True},
    ]},
    {"name": "agents", "description": "List your agents"},
    {"name": "use", "description": "Keep talking to one agent", "options": [
        {"type": 3, "name": "name", "description": "Agent name, or 'default'", "required": False},
    ]},
    {"name": "new", "description": "Start a fresh conversation"},
    {"name": "stop", "description": "Stop what the agent is doing"},
    {"name": "help", "description": "What Checkme can do here"},
]


def verify_ed25519(public_key_hex: str, signature_hex: str, timestamp: str, raw: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        key.verify(bytes.fromhex(signature_hex), str(timestamp).encode() + raw)
        return True
    except (ValueError, InvalidSignature):
        return False


class DiscordChannel(Channel):
    id = "discord"
    label = "Discord"
    capabilities = Capabilities(buttons=True, media=False, text_max=TEXT_MAX, markup="markdown")
    always_answer = True

    def __init__(self, settings=None, transport: httpx.AsyncBaseTransport | None = None):
        self._s = settings
        self._transport = transport
        self._tokens: dict[str, dict] = {}  # address -> {"token", "at", "original_used"}
        self._dm: dict[str, str] = {}

    @property
    def s(self):
        return self._s or get_settings()

    def enabled(self) -> bool:
        return bool(self.s.discord_application_id and self.s.discord_public_key and self.s.discord_bot_token)

    def format(self, md: str) -> str:
        return (md or "").strip()

    def _client(self, timeout: float = 20) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=self._transport)

    async def _req(self, method: str, path: str, payload: dict | list | None = None, bot: bool = True) -> dict:
        headers = {"Authorization": f"Bot {self.s.discord_bot_token}"} if bot else {}
        try:
            async with self._client() as client:
                resp = await client.request(method, f"{API}{path}", json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise SendError(f"Discord {method} failed: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            code = ""
            try:
                code = str((resp.json() or {}).get("code") or "")
            except ValueError:
                pass
            raise SendError(f"Discord {method} failed: HTTP {resp.status_code} {code}".strip())
        try:
            data = resp.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {"items": data}

    # ---- inbound ----
    def verify(self, raw: bytes, signature: str | None, timestamp: str | None) -> bool:
        key = str(self.s.discord_public_key or "")
        if not key or not signature or not timestamp:
            return False
        return verify_ed25519(key, signature, timestamp, raw)

    @staticmethod
    def private(interaction: dict) -> bool:
        """A DM with the bot or a private channel; never a server channel."""
        return not interaction.get("guild_id") and interaction.get("context") in (None, 1, 2)

    def parse_inbound(self, interaction: dict) -> list[Inbound]:
        if not isinstance(interaction, dict) or not self.private(interaction):
            return []
        user = (interaction.get("member") or {}).get("user") or interaction.get("user") or {}
        if not user.get("id") or user.get("bot"):
            return []
        base = {"message_id": str(interaction.get("id") or ""), "address": str(user["id"]), "channel": self.id,
                "name": str(user.get("global_name") or user.get("username") or "")[:120]}
        if not base["message_id"]:
            return []
        data = interaction.get("data") or {}
        if interaction.get("type") == COMPONENT:
            return [Inbound(kind="button", button_id=str(data.get("custom_id") or ""), **base)]
        if interaction.get("type") != COMMAND:
            return []
        opts = {o.get("name"): o.get("value") for o in data.get("options") or [] if isinstance(o, dict)}
        name = str(data.get("name") or "")
        if name == "ask":
            text = str(opts.get("message") or "")
            att = ((data.get("resolved") or {}).get("attachments") or {}).get(str(opts.get("file") or ""))
            if att:
                mime = str(att.get("content_type") or "")
                kind = "audio" if mime.startswith("audio/") else "image" if mime.startswith("image/") else "document"
                return [Inbound(kind=kind, text=text, media_id=str(att.get("url") or ""), mime_type=mime,
                                filename=str(att.get("filename") or ""), extra={"size": att.get("size")}, **base)]
            return [Inbound(kind="text", text=text, **base)]
        if name == "link":
            return [Inbound(kind="text", text=f"link {str(opts.get('code') or '').strip()}", **base)]
        if name == "use":
            return [Inbound(kind="text", text=f"/use {opts.get('name') or ''}".strip(), **base)]
        if name in {"agents", "new", "stop", "help"}:
            return [Inbound(kind="text", text=f"/{name}", **base)]
        return []

    def acknowledge(self, interaction: dict) -> dict:
        """The immediate HTTP response to an interaction; remembers its token for the replies that follow."""
        kind = interaction.get("type")
        if kind == PING:
            return {"type": PONG}
        if not self.private(interaction):
            return {"type": MESSAGE, "data": {"flags": EPHEMERAL, "content": "Checkme answers in a direct message: open a DM with me and use /ask there."}}
        user = (interaction.get("member") or {}).get("user") or interaction.get("user") or {}
        if user.get("id") and interaction.get("token"):
            self._tokens[str(user["id"])] = {"token": str(interaction["token"]), "at": time.monotonic(), "original_used": kind == COMPONENT}
        if kind == COMPONENT:
            return {"type": DEFERRED_UPDATE}
        return {"type": DEFERRED_MESSAGE}

    # ---- outbound ----
    def _message(self, part: dict) -> dict:
        kind = part.get("type")
        if kind == "media":
            return {"content": f"[{part.get('filename') or 'Download the file'}]({part['url']})"}
        body: dict = {"content": str(part.get("text") or "")[:TEXT_MAX] or "…", "allowed_mentions": {"parse": []}}
        if kind == "buttons":
            row = []
            for bid, title in [tuple(b) for b in part.get("buttons") or []][:5]:
                style = 3 if str(bid).startswith("wa:ap:") else 4 if str(bid).startswith("wa:dn:") else 1
                row.append({"type": 2, "style": style, "label": str(title)[:80], "custom_id": str(bid)[:100]})
            body["components"] = [{"type": 1, "components": row}]
        return body

    async def send(self, address: str, part: dict) -> str:
        body = self._message(part)
        tok = self._tokens.get(address)
        if tok and time.monotonic() - tok["at"] < TOKEN_TTL_S:
            app = self.s.discord_application_id
            try:
                if not tok["original_used"]:
                    tok["original_used"] = True
                    data = await self._req("PATCH", f"/webhooks/{app}/{tok['token']}/messages/@original", body, bot=False)
                else:
                    data = await self._req("POST", f"/webhooks/{app}/{tok['token']}", body, bot=False)
                return str(data.get("id") or "")
            except SendError as exc:
                log.info("discord follow-up failed, using a DM: %s", exc)
                self._tokens.pop(address, None)
        dm = self._dm.get(address)
        if not dm:
            dm = str((await self._req("POST", "/users/@me/channels", {"recipient_id": address})).get("id") or "")
            if not dm:
                raise SendError("Discord couldn't open a DM")
            self._dm[address] = dm
        data = await self._req("POST", f"/channels/{dm}/messages", body)
        return str(data.get("id") or "")

    async def download(self, media_id: str) -> tuple[bytes, str]:
        url = str(media_id or "")
        if not url.startswith(_CDN):
            raise SendError("Unexpected Discord file URL")
        limit = get_settings().attachment_max_bytes
        try:
            async with self._client(60) as client:
                resp = await client.get(url)
        except httpx.HTTPError as exc:
            raise SendError(f"Discord download failed: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise SendError(f"Discord download failed: HTTP {resp.status_code}")
        if len(resp.content) > limit:
            raise SendError("That file is larger than the 25 MB limit")
        return resp.content, str(resp.headers.get("content-type") or "application/octet-stream").split(";")[0]

    # ---- linking and setup ----
    def link_info(self, code: str) -> dict:
        app = str(self.s.discord_application_id or "")
        deep = f"https://discord.com/oauth2/authorize?client_id={app}&integration_type=1&scope=applications.commands" if app else ""
        return {"message": f"/link {code}", "deep_link": deep,
                "instructions": "Add the Checkme app to your Discord account, then in a DM with it type the command below."}

    async def startup(self) -> None:
        """Register the slash commands (bulk overwrite, idempotent): usable in DMs and as a user-installed app."""
        if not self.enabled():
            return
        cmds = [{**c, "integration_types": [0, 1], "contexts": [1, 2]} for c in COMMANDS]
        try:
            await self._req("PUT", f"/applications/{self.s.discord_application_id}/commands", cmds)
            log.info("discord commands registered")
        except SendError as exc:
            log.warning("discord command registration failed: %s", exc)


CHANNEL = register(DiscordChannel())
