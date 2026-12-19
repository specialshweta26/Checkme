"""Slack on the channel registry: the Checkme Slack app, talked to in a direct message (Events API + bot token).

- Inbound: the Events API posts to /api/channels/slack/events, and button presses go to /api/channels/slack/
  interactions. Both are signed with the app's signing secret (v0 HMAC over "v0:<timestamp>:<body>", rejected when
  older than 5 minutes). Only direct messages from people are accepted: bots, edits, joins and channels are not.
- Address: "<team id>:<user id>". Slack user ids are only unique inside a workspace.
- Tokens: with SLACK_CLIENT_ID/SECRET any workspace can install the app ("Add to Slack"). Each workspace's bot token
  is stored encrypted in channel_installs, and the person who installed it is linked right away. SLACK_BOT_TOKEN
  alone serves the one workspace it belongs to.
- Replies are mrkdwn. Approvals and options are Block Kit buttons. Files the agent attaches go out as links."""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from urllib.parse import urlencode

import httpx

from app.channels.formatting import to_slack
from app.channels.provider import Inbound, SendError
from app.channels.registry import Capabilities, Channel, register
from app.config import get_settings

log = logging.getLogger(__name__)

API = "https://slack.com/api"
TEXT_MAX = 3900  # Slack truncates a message's text over ~4,000 characters
MAX_SKEW_S = 300
SCOPES = "chat:write,im:history,im:read,im:write,users:read,files:read"
_FILE_HOSTS = ("https://files.slack.com/",)


def signature(secret: str, timestamp: str, raw: bytes) -> str:
    base = b"v0:" + str(timestamp).encode() + b":" + raw
    return "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()


def split_address(address: str) -> tuple[str, str]:
    team, _, user = str(address or "").partition(":")
    return team, user


class SlackChannel(Channel):
    id = "slack"
    label = "Slack"
    capabilities = Capabilities(buttons=True, media=False, threads=True, reactions=True, text_max=TEXT_MAX, markup="slack")

    def __init__(self, settings=None, transport: httpx.AsyncBaseTransport | None = None, tokens: dict | None = None):
        self._s = settings
        self._transport = transport
        self._tokens: dict[str, str] = dict(tokens or {})  # team id -> bot token (cache, or fixed in tests)
        self._fixed = tokens is not None
        self._dm: dict[str, str] = {}  # address -> DM channel id

    @property
    def s(self):
        return self._s or get_settings()

    # ---- config ----
    def enabled(self) -> bool:
        return bool(self.s.slack_signing_secret and (self.s.slack_bot_token or self.oauth_enabled()))

    def oauth_enabled(self) -> bool:
        return bool(self.s.slack_client_id and self.s.slack_client_secret)

    def format(self, md: str) -> str:
        return to_slack(md)

    def _client(self, timeout: float = 20) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=self._transport)

    async def token(self, team: str) -> str:
        if team in self._tokens:
            return self._tokens[team]
        tok = ""
        if not self._fixed:
            try:
                from app.db import SessionLocal
                from app.models import ChannelInstall
                from app.security import decrypt

                async with SessionLocal() as db:
                    row = await db.get(ChannelInstall, (self.id, team))
                    tok = (decrypt(row.token_enc) or "") if row is not None else ""
            except Exception as exc:  # noqa: BLE001
                log.info("slack install lookup failed: %s", type(exc).__name__)
        tok = tok or str(self.s.slack_bot_token or "")
        if tok:
            self._tokens[team] = tok
        return tok

    def forget(self, team: str) -> None:
        self._tokens.pop(team, None)

    async def call(self, method: str, token: str, payload: dict | None = None, form: bool = False) -> dict:
        if not token:
            raise SendError("Slack isn't installed in that workspace")
        try:
            async with self._client() as client:
                if form:
                    resp = await client.post(f"{API}/{method}", data=payload or {})
                else:
                    resp = await client.post(f"{API}/{method}", json=payload or {}, headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as exc:
            raise SendError(f"Slack {method} failed: {type(exc).__name__}") from exc
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code >= 400 or not data.get("ok"):
            raise SendError(f"Slack {method} failed: HTTP {resp.status_code} {str(data.get('error') or '')[:80]}".strip())
        return data

    # ---- inbound ----
    def verify(self, raw: bytes, timestamp: str | None, header: str | None, now: float | None = None) -> bool:
        secret = str(self.s.slack_signing_secret or "")
        if not secret or not timestamp or not header:
            return False
        try:
            if abs((now or time.time()) - int(timestamp)) > MAX_SKEW_S:
                return False
        except ValueError:
            return False
        return hmac.compare_digest(signature(secret, timestamp, raw), header.strip())

    def parse_inbound(self, envelope: dict) -> list[Inbound]:
        """An Events API envelope -> at most one message (a person's DM to the bot)."""
        if not isinstance(envelope, dict) or envelope.get("type") != "event_callback":
            return []
        ev = envelope.get("event") or {}
        team = str(envelope.get("team_id") or ev.get("team") or "")
        if ev.get("type") != "message" or ev.get("channel_type") != "im" or not team:
            return []
        if ev.get("bot_id") or ev.get("subtype") not in (None, "", "file_share"):
            return []  # our own replies, edits, deletions, joins
        user = str(ev.get("user") or "")
        if not user:
            return []
        base = {
            "message_id": str(envelope.get("event_id") or ev.get("client_msg_id") or ev.get("ts") or ""),
            "address": f"{team}:{user}", "channel": self.id, "raw_type": str(ev.get("subtype") or "message"),
            "extra": {"dm": str(ev.get("channel") or ""), "ts": str(ev.get("ts") or "")},
        }
        if not base["message_id"]:
            return []
        text = str(ev.get("text") or "")
        files = [f for f in ev.get("files") or [] if isinstance(f, dict)]
        if files:
            f = files[0]
            mime = str(f.get("mimetype") or "")
            kind = "audio" if mime.startswith("audio/") else "image" if mime.startswith("image/") else "document"
            return [Inbound(kind=kind, text=text, media_id=str(f.get("url_private_download") or f.get("url_private") or ""),
                            mime_type=mime, filename=str(f.get("name") or ""), **base)]
        return [Inbound(kind="text", text=text, **base)]

    def parse_interaction(self, payload: dict) -> list[Inbound]:
        """A Block Kit button press -> a button message."""
        if not isinstance(payload, dict) or payload.get("type") != "block_actions":
            return []
        user = payload.get("user") or {}
        team = str((payload.get("team") or {}).get("id") or user.get("team_id") or "")
        actions = [a for a in payload.get("actions") or [] if isinstance(a, dict)]
        if not team or not user.get("id") or not actions:
            return []
        a = actions[0]
        return [
            Inbound(
                message_id=f"act:{payload.get('trigger_id') or a.get('action_ts') or ''}", address=f"{team}:{user['id']}",
                kind="button", channel=self.id, button_id=str(a.get("value") or ""), text=str((a.get("text") or {}).get("text") or ""),
                extra={"response_url": str(payload.get("response_url") or "")},
            )
        ]

    # ---- outbound ----
    async def _dm_channel(self, address: str, token: str) -> str:
        if address in self._dm:
            return self._dm[address]
        _, user = split_address(address)
        data = await self.call("conversations.open", token, {"users": user})
        dm = str((data.get("channel") or {}).get("id") or "")
        if not dm:
            raise SendError("Slack conversations.open returned no channel")
        self._dm[address] = dm
        return dm

    async def send(self, address: str, part: dict) -> str:
        team, _ = split_address(address)
        token = await self.token(team)
        dm = await self._dm_channel(address, token)
        kind = part.get("type")
        text = str(part.get("text") or "")
        payload: dict = {"channel": dm, "text": text[:TEXT_MAX], "unfurl_links": False, "unfurl_media": False}
        if kind == "buttons":
            buttons = [tuple(b) for b in part.get("buttons") or []][:5]
            elements = []
            for i, (bid, title) in enumerate(buttons):
                el = {"type": "button", "text": {"type": "plain_text", "text": str(title)[:75]}, "value": str(bid)[:2000], "action_id": f"checkme_{i}"}
                if str(bid).startswith("wa:ap:"):
                    el["style"] = "primary"
                elif str(bid).startswith("wa:dn:"):
                    el["style"] = "danger"
                elements.append(el)
            payload["blocks"] = [
                {"type": "section", "text": {"type": "mrkdwn", "text": text[:2900] or " "}},
                {"type": "actions", "elements": elements},
            ]
        elif kind == "media":
            payload["text"] = f"<{part['url']}|{part.get('filename') or 'Download the file'}>"
        data = await self.call("chat.postMessage", token, payload)
        return str(data.get("ts") or "")

    async def download(self, media_id: str) -> tuple[bytes, str]:
        """``media_id`` is the file's url_private_download; Slack serves it to the workspace's bot token only."""
        url = str(media_id or "")
        if not url.startswith(_FILE_HOSTS):
            raise SendError("Unexpected Slack file URL")
        team = url.removeprefix("https://files.slack.com/files-pri/").split("-", 1)[0]
        token = await self.token(team) or str(self.s.slack_bot_token or "")
        limit = get_settings().attachment_max_bytes
        try:
            async with self._client(60) as client:
                resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as exc:
            raise SendError(f"Slack download failed: {type(exc).__name__}") from exc
        if resp.status_code >= 400 or "text/html" in resp.headers.get("content-type", ""):
            raise SendError(f"Slack download failed: HTTP {resp.status_code}")
        if len(resp.content) > limit:
            raise SendError("That file is larger than the 25 MB limit")
        return resp.content, str(resp.headers.get("content-type") or "application/octet-stream").split(";")[0]

    # ---- linking and install ----
    def link_info(self, code: str) -> dict:
        app = str(self.s.slack_app_id or "")
        deep = f"https://slack.com/app_redirect?app={app}" if app else ""
        return {"message": f"link {code}", "deep_link": deep,
                "instructions": f"Open the Checkme app in Slack (Apps → Checkme → Messages) and send “link {code}”."}

    def install_url(self, state: str) -> str:
        redirect = str(self.s.public_web_url or "").rstrip("/") + "/api/channels/slack/oauth/callback"
        return "https://slack.com/oauth/v2/authorize?" + urlencode(
            {"client_id": self.s.slack_client_id, "scope": SCOPES, "redirect_uri": redirect, "state": state}
        )

    async def exchange(self, code: str) -> dict:
        """OAuth code -> {team_id, team_name, token, bot_user_id, user_id}."""
        redirect = str(self.s.public_web_url or "").rstrip("/") + "/api/channels/slack/oauth/callback"
        data = await self.call(
            "oauth.v2.access", "-",
            {"client_id": self.s.slack_client_id, "client_secret": self.s.slack_client_secret, "code": code, "redirect_uri": redirect},
            form=True,
        )
        team = data.get("team") or {}
        return {
            "team_id": str(team.get("id") or ""), "team_name": str(team.get("name") or "")[:200],
            "token": str(data.get("access_token") or ""), "bot_user_id": str(data.get("bot_user_id") or ""),
            "user_id": str((data.get("authed_user") or {}).get("id") or ""), "app_id": str(data.get("app_id") or ""),
        }

    def describe(self) -> dict:
        return {**super().describe(), "install": self.oauth_enabled()}


CHANNEL = register(SlackChannel())
