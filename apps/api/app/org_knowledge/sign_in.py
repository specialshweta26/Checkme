"""Connect Memoryx by signing in there, instead of pasting a service key (docs/ORG_KNOWLEDGE.md "Signing in").

OAuth 2.1 with PKCE. Lumio registers itself with the Memoryx the user named and asks for the API permissions its memory
needs (``users memory:read memory:write knowledge:read``). The person signs in on Memoryx's own page, picks one project
and allows it. What Memoryx hands back is a service key for that project only, so from there on the link is the same as
one made with a pasted key (``agent_memory.connect``), and it is listed and can be revoked in Memoryx.

Each connection registers its own client: Memoryx replaces the key of a client that signs in again, and one person may
connect a project for themselves and another for a team.

The answer comes back to whichever browser the person signed in with. When that browser isn't signed in to Lumio as the
one who started (the desktop app opens Memoryx in the normal browser), they are shown which account is being connected
and have to confirm, so nobody can be led to connect their Memoryx to someone else's Lumio.
"""

from __future__ import annotations

import json
import logging
import secrets
import uuid
from typing import Any
from urllib.parse import urlencode, urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.cache import get_redis
from app.models import KnowledgeBase, MemoryErasure, User
from app.org_knowledge import service
from app.security import decrypt, encrypt, pkce_pair

log = logging.getLogger(__name__)

SCOPE = "users memory:read memory:write knowledge:read"
WAIT_S = 900  # to sign in; Memoryx's own code lasts 10 minutes
KEEP_S = 900  # the outcome, for the page that is waiting for it
OLD_MEMORYX = "This Memoryx can't be connected by signing in yet. Update it, or use a service key instead."
EXPIRED = "That sign-in took too long or was already used. Start it again."


def redirect_uri() -> str:
    return f"{get_settings().public_web_url.rstrip('/')}/api/memory-providers/sign-in/callback"


async def _http(method: str, url: str, *, json_body: dict | None = None, form: dict | None = None) -> tuple[int, dict]:
    """One request to a Memoryx sign-in address. (0, {}) when it can't be reached."""
    import httpx

    from app.connectors.urlsafety import UnsafeUrl, validate_public_url

    try:
        await validate_public_url(url)
    except UnsafeUrl as exc:
        raise service.KnowledgeError(str(exc)) from exc
    try:
        async with httpx.AsyncClient(timeout=service.TIMEOUT_S, follow_redirects=False) as client:
            resp = await client.request(method, url, json=json_body, data=form, headers={"Accept": "application/json", "User-Agent": "Lumio/1.0"})
    except httpx.HTTPError:
        return 0, {}
    try:
        data = resp.json()
    except ValueError:
        data = {}
    return resp.status_code, data if isinstance(data, dict) else {}


def _same_server(base_url: str, url: Any) -> bool:
    a, b = urlparse(base_url), urlparse(str(url or ""))
    return bool(b.hostname) and (a.scheme, a.netloc) == (b.scheme, b.netloc)


async def _discover(base_url: str) -> dict:
    status, meta = await _http("GET", f"{base_url}/.well-known/oauth-authorization-server")
    if status == 0 or status >= 500:
        raise service.KnowledgeError("Couldn't reach Memoryx at that address. Try again in a minute.")
    offered = meta.get("scopes_supported")
    if not isinstance(offered, list) or not set(SCOPE.split()) <= set(offered):
        raise service.KnowledgeError(OLD_MEMORYX)
    ends = {k: meta.get(k) for k in ("authorization_endpoint", "token_endpoint", "registration_endpoint")}
    if not all(_same_server(base_url, url) for url in ends.values()):  # it may only speak for itself
        raise service.KnowledgeError("That address sends sign-ins to another site, so it wasn't used. Check the Memoryx address.")
    return ends


async def start(db: AsyncSession, user: User, body: dict) -> dict:
    """{"url": where to sign in, "attempt": what to ask about later}."""
    base_url = service.clean_base_url(body.get("base_url", ""))
    team_id = await service.managed_team(db, user, body.get("team_id"))
    ends = await _discover(base_url)
    status, client = await _http("POST", ends["registration_endpoint"], json_body={
        "client_name": "Lumio (for a team)" if team_id else "Lumio", "redirect_uris": [redirect_uri()], "grant_types": ["authorization_code"],
        "response_types": ["code"], "token_endpoint_auth_method": "none"})  # fmt: skip
    client_id = str(client.get("client_id") or "")
    if status not in (200, 201) or not client_id:
        raise service.KnowledgeError("Memoryx didn't accept the sign-in request. Try again in a minute.")
    verifier, challenge = pkce_pair()
    state, attempt = secrets.token_urlsafe(32), secrets.token_urlsafe(16)
    saved = {"user_id": str(user.id), "team_id": str(team_id) if team_id else "", "base_url": base_url, "client_id": client_id,
             "verifier": verifier, "token_endpoint": ends["token_endpoint"], "attempt": attempt}  # fmt: skip
    await get_redis().set(f"mx_sign_in:{state}", encrypt(saved), ex=WAIT_S)
    # Connecting again: Memoryx's page starts on the project already in use.
    used = next((r.project_id for r, _ in await service.visible(db, user) if r.team_id == team_id and r.base_url == base_url), "")
    query = urlencode({**({"project": used} if used else {}), "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri(), "scope": SCOPE, "state": state,
                       "code_challenge": challenge, "code_challenge_method": "S256"})  # fmt: skip
    return {"url": f"{ends['authorization_endpoint']}?{query}", "attempt": attempt}


async def waiting(state: str | None, *, take: bool = False) -> dict | None:
    """What was saved for this sign-in. ``take`` uses it up: it finishes once."""
    if not state or len(state) > 100:
        return None
    key = f"mx_sign_in:{state}"
    raw = await (get_redis().getdel(key) if take else get_redis().get(key))
    text = decrypt(raw.decode() if isinstance(raw, bytes) else raw) if raw else None
    return json.loads(text) if text else None


async def _outcome(saved: dict, out: dict) -> dict:
    await get_redis().set(f"mx_signed_in:{saved['user_id']}:{saved['attempt']}", encrypt(out), ex=KEEP_S)
    return out


async def outcome(user: User, attempt: str) -> dict:
    """{} while the person is still signing in, then what ``connect`` said or {"error"}."""
    raw = await get_redis().get(f"mx_signed_in:{user.id}:{attempt[:100]}")
    text = decrypt(raw.decode() if isinstance(raw, bytes) else raw) if raw else None
    return json.loads(text) if text else {}


async def finish(db: AsyncSession, state: str | None, code: str | None, error: str | None = None) -> dict:
    """Turn Memoryx's answer into a link. Returns the saved sign-in with "result"; raises KnowledgeError when there is none."""
    from app.org_knowledge import agent_memory

    saved = await waiting(state, take=True)
    if saved is None:
        raise service.KnowledgeError(EXPIRED)
    if error or not code:
        cancelled = error == "access_denied"
        return {**saved, "result": await _outcome(saved, {"error": "You cancelled the sign-in, so nothing was connected." if cancelled else "Memoryx didn't complete the sign-in. Try again."})}
    user = await db.get(User, uuid.UUID(saved["user_id"]))
    if user is None:
        raise service.KnowledgeError(EXPIRED)
    token = ""
    try:
        _, data = await _http("POST", saved["token_endpoint"], form={
            "grant_type": "authorization_code", "code": code, "code_verifier": saved["verifier"], "client_id": saved["client_id"], "redirect_uri": redirect_uri()})  # fmt: skip
        token = str(data.get("access_token") or "")
        if not token:
            raise service.KnowledgeError("Memoryx didn't complete the sign-in. Try again.")
        out = await agent_memory.connect(db, user, {"base_url": saved["base_url"], "api_key": token, "team_id": saved["team_id"] or None,
                                                    "project_id": str(data.get("project_id") or "")})  # fmt: skip
        if "connected" not in out:
            raise service.KnowledgeError("Memoryx didn't say which project you picked. Try again.")
    except service.KnowledgeError as exc:
        await db.rollback()
        if token:
            await _give_back(saved["base_url"], token)
        out = {"error": str(exc)}
    return {**saved, "result": await _outcome(saved, out)}


async def _give_back(base_url: str, token: str) -> None:
    """Tell Memoryx a key is no longer used. It ends only keys that came from signing in; one made by hand stays, and so does
    everything on a Memoryx that doesn't know the request. Never fails what the user was doing."""
    try:
        await _http("POST", f"{base_url}/oauth/revoke", form={"token": token})
    except Exception as exc:  # noqa: BLE001
        log.info("memoryx key not given back: %s", type(exc).__name__)


async def release(db: AsyncSession, base_url: str, key_enc: str | None) -> None:
    """A link stopped using this key. It is given back unless another link or a queued erasure still needs it; the last
    erasure releases it again."""
    if not key_enc:
        return
    for model in (KnowledgeBase, MemoryErasure):
        if (await db.execute(select(model.id).where(model.key_enc == key_enc).limit(1))).first():
            return
    token = decrypt(key_enc)
    if token:
        await _give_back(base_url, token)
