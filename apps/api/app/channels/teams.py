"""Microsoft Teams on the channel registry: the Checkme bot in a personal (1:1) chat, over the Bot Framework.

- Inbound: Bot Framework posts activities to /api/channels/teams/messages with a bearer JWT. It is verified with
  RS256 against Microsoft's published signing keys (OpenID metadata at login.botframework.com). The issuer must be
  https://api.botframework.com, the audience must be TEAMS_APP_ID, and the token's serviceUrl claim must match the
  activity's. Only personal chats are accepted: no team channels, group chats or other bots.
- Address: "<serviceUrl>|<conversation id>". The bot needs both to reply, and both are stable for a user's 1:1 chat
  with it. Before a bot token is sent to a serviceUrl, the URL must be an https Microsoft host (an allowlist), so a
  stored address can never send the token elsewhere.
- Outbound: a client-credentials token (cached until shortly before it expires). Replies are markdown activities.
  Approvals and options are Adaptive Card buttons, whose Action.Submit data carries the shared button id."""

from __future__ import annotations

import logging
import time
from urllib.parse import quote, urlparse

import httpx

from app.channels.provider import Inbound, SendError
from app.channels.registry import Capabilities, Channel, register
from app.config import get_settings

log = logging.getLogger(__name__)

OPENID = "https://login.botframework.com/v1/.well-known/openidconfiguration"
ISSUER = "https://api.botframework.com"
SCOPE = "https://api.botframework.com/.default"
TEXT_MAX = 25000
_SERVICE_HOSTS = (".botframework.com", ".trafficmanager.net", ".teams.microsoft.com", ".botframework.us", ".botframework.azure.us")


def service_url_ok(url: str) -> bool:
    p = urlparse(str(url or ""))
    host = (p.hostname or "").lower()
    return p.scheme == "https" and any(host.endswith(sfx) for sfx in _SERVICE_HOSTS)


def split_address(address: str) -> tuple[str, str]:
    service, _, conv = str(address or "").partition("|")
    return service.rstrip("/"), conv


class TeamsChannel(Channel):
    id = "teams"
    label = "Microsoft Teams"
    capabilities = Capabilities(buttons=True, media=False, typing=True, text_max=TEXT_MAX, markup="markdown")

    def __init__(self, settings=None, transport: httpx.AsyncBaseTransport | None = None, jwk_client=None):
        self._s = settings
        self._transport = transport
        self._token: tuple[str, float] = ("", 0.0)
        self._jwks = jwk_client

    @property
    def s(self):
        return self._s or get_settings()

    def enabled(self) -> bool:
        return bool(self.s.teams_app_id and self.s.teams_app_password)

    def format(self, md: str) -> str:
        return (md or "").strip()

    def _client(self, timeout: float = 20) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=self._transport)

    # ---- inbound ----
    def _jwk_client(self):
        if self._jwks is None:
            import jwt

            meta = httpx.get(OPENID, timeout=10).json()
            self._jwks = jwt.PyJWKClient(str(meta["jwks_uri"]), cache_keys=True, lifespan=24 * 3600)
        return self._jwks

    def verify(self, authorization: str | None, service_url: str) -> bool:
        """Blocking (fetches keys on first use): call it in a thread."""
        import jwt

        if not authorization or not authorization.lower().startswith("bearer "):
            return False
        token = authorization.split(" ", 1)[1].strip()
        try:
            key = self._jwk_client().get_signing_key_from_jwt(token).key
            claims = jwt.decode(token, key, algorithms=["RS256"], audience=self.s.teams_app_id, issuer=ISSUER, leeway=300)
        except Exception as exc:  # noqa: BLE001 - any failure means "not from Bot Framework"
            log.info("teams token rejected: %s", type(exc).__name__)
            return False
        claim_url = str(claims.get("serviceurl") or claims.get("serviceUrl") or "").rstrip("/")
        return bool(claim_url) and claim_url == str(service_url or "").rstrip("/")

    def parse_inbound(self, activity: dict) -> list[Inbound]:
        if not isinstance(activity, dict) or activity.get("type") != "message":
            return []
        conv = activity.get("conversation") or {}
        sender = activity.get("from") or {}
        service = str(activity.get("serviceUrl") or "").rstrip("/")
        if conv.get("conversationType") not in (None, "personal") or conv.get("isGroup"):
            return []
        if not sender.get("id") or sender.get("role") == "bot" or not conv.get("id") or not service_url_ok(service):
            return []
        tenant = str((conv.get("tenantId") or (activity.get("channelData") or {}).get("tenant", {}).get("id") or ""))
        allowed_tenant = str(self.s.teams_tenant_id or "")
        if allowed_tenant and tenant and tenant != allowed_tenant:
            return []
        base = {"message_id": str(activity.get("id") or ""), "address": f"{service}|{conv['id']}", "channel": self.id,
                "name": str(sender.get("name") or "")[:120], "extra": {"aad": str(sender.get("aadObjectId") or "")}}
        if not base["message_id"]:
            return []
        value = activity.get("value")
        if isinstance(value, dict) and value.get("checkme"):
            return [Inbound(kind="button", button_id=str(value["checkme"]), **base)]
        text = str(activity.get("text") or "")
        text = text.replace("<at>Checkme</at>", "").strip()
        return [Inbound(kind="text", text=text, **base)] if text else [Inbound(kind="other", **base)]

    # ---- outbound ----
    async def token(self) -> str:
        tok, exp = self._token
        if tok and time.monotonic() < exp - 120:
            return tok
        tenant = str(self.s.teams_tenant_id or "botframework.com")
        url = f"https://login.microsoftonline.com/{quote(tenant)}/oauth2/v2.0/token"
        try:
            async with self._client() as client:
                resp = await client.post(url, data={"grant_type": "client_credentials", "client_id": self.s.teams_app_id,
                                                    "client_secret": self.s.teams_app_password, "scope": SCOPE})
        except httpx.HTTPError as exc:
            raise SendError(f"Teams token failed: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise SendError(f"Teams token failed: HTTP {resp.status_code}")
        data = resp.json()
        self._token = (str(data.get("access_token") or ""), time.monotonic() + int(data.get("expires_in") or 3600))
        return self._token[0]

    def activity(self, part: dict) -> dict:
        kind = part.get("type")
        if kind == "media":
            return {"type": "message", "textFormat": "markdown", "text": f"[{part.get('filename') or 'Download the file'}]({part['url']})"}
        text = str(part.get("text") or "")[:TEXT_MAX]
        act: dict = {"type": "message", "textFormat": "markdown", "text": text}
        if kind == "buttons":
            actions = []
            for bid, title in [tuple(b) for b in part.get("buttons") or []][:6]:
                a = {"type": "Action.Submit", "title": str(title)[:40], "data": {"checkme": str(bid)}}
                if str(bid).startswith("wa:ap:"):
                    a["style"] = "positive"
                elif str(bid).startswith("wa:dn:"):
                    a["style"] = "destructive"
                actions.append(a)
            act = {"type": "message", "attachments": [{
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": {"type": "AdaptiveCard", "version": "1.4", "body": [{"type": "TextBlock", "text": text[:3000], "wrap": True}],
                            "actions": actions},
            }]}
        return act

    async def _post(self, address: str, body: dict) -> dict:
        service, conv = split_address(address)
        if not service_url_ok(service) or not conv:
            raise SendError("Teams address isn't a Bot Framework conversation")
        token = await self.token()
        url = f"{service}/v3/conversations/{quote(conv, safe='')}/activities"
        try:
            async with self._client() as client:
                resp = await client.post(url, json=body, headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as exc:
            raise SendError(f"Teams send failed: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise SendError(f"Teams send failed: HTTP {resp.status_code}")
        try:
            return resp.json() or {}
        except ValueError:
            return {}

    async def send(self, address: str, part: dict) -> str:
        return str((await self._post(address, self.activity(part))).get("id") or "")

    async def typing(self, address: str) -> None:
        try:
            await self._post(address, {"type": "typing"})
        except SendError:
            pass

    def link_info(self, code: str) -> dict:
        app = str(self.s.teams_app_id or "")
        deep = f"https://teams.microsoft.com/l/chat/0/0?users=28:{app}" if app else ""
        return {"message": f"link {code}", "deep_link": deep,
                "instructions": "Open a chat with the Checkme bot in Microsoft Teams and send the message below."}


CHANNEL = register(TeamsChannel())
