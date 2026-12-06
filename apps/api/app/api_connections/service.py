"""Saved HTTP API connections (docs/AGENT_BUILDER.md "API connections").

A user saves a base URL, an optional auth header (its value is encrypted) and the methods agents may use. Agents call
it with the http_request tool (app/api_connections/tool.py). Every request:

- stays on the base URL's host and under its path, with no redirects followed;
- resolves to a public address (app/connectors/urlsafety.py), checked again on every call;
- uses only the allowed methods; anything but GET and HEAD asks for approval like any other write.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any
from urllib.parse import urlencode, urlparse

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ApiConnection, User, WorkspaceAgent
from app.security import decrypt, encrypt

METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
READ_METHODS = ("GET", "HEAD")
MAX_CONNECTIONS = 30
MAX_RESPONSE = 1_000_000  # bytes read from a response
MAX_BODY = 200_000  # bytes sent
TIMEOUT_S = 30
_SLUG = re.compile(r"[^a-z0-9]+")
_BLOCKED_HEADERS = {"host", "cookie", "content-length", "transfer-encoding", "connection", "proxy-authorization"}


class ApiError(ValueError):
    pass


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit] if value is not None else ""


def slugify(name: str) -> str:
    return _SLUG.sub("-", (name or "").lower()).strip("-")[:50] or "api"


def clean_base_url(raw: str) -> str:
    url = str(raw or "").strip()
    p = urlparse(url)
    if p.scheme not in ("https", "http") or not p.hostname:
        raise ApiError("The base URL must start with https:// and name a host.")
    if p.username or p.password:
        raise ApiError("Put credentials in the auth header, not in the URL.")
    if p.query or p.fragment:
        raise ApiError("The base URL can't have a query (?…) or fragment (#…).")
    return url.rstrip("/")


def clean_methods(raw: Any) -> list[str]:
    methods = [str(m).upper().strip() for m in (raw or ["GET"]) if str(m).strip()]
    bad = [m for m in methods if m not in METHODS]
    if bad:
        raise ApiError(f"Methods must be among: {', '.join(METHODS)}.")
    return [m for m in METHODS if m in methods] or ["GET"]


def clean_header_name(raw: Any) -> str:
    name = str(raw or "").strip()
    if name and not re.fullmatch(r"[A-Za-z0-9-]{1,80}", name):
        raise ApiError("The auth header name can only have letters, digits and dashes.")
    if name.lower() in _BLOCKED_HEADERS:
        raise ApiError("That header can't be used for auth.")
    return name


def serialize(row: ApiConnection) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "slug": row.slug,
        "description": row.description or "",
        "base_url": row.base_url,
        "auth_header": row.auth_header or "",
        "has_secret": bool(row.auth_value_enc),
        "allowed_methods": list(row.allowed_methods or ["GET"]),
        "agent_ids": [str(a) for a in (row.agent_ids or [])],
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def _check_agents(db: AsyncSession, user: User, ids: list) -> list[str]:
    out: list[str] = []
    for raw in ids or []:
        try:
            uid = uuid.UUID(str(raw))
        except (TypeError, ValueError) as exc:
            raise ApiError("Each agent id must be valid.") from exc
        row = await db.get(WorkspaceAgent, uid)
        if row is None or row.user_id != user.id:
            raise ApiError("That names an agent you don't have.")
        if str(uid) not in out:
            out.append(str(uid))
    return out


async def list_for(db: AsyncSession, user: User) -> list[ApiConnection]:
    return list(
        (await db.execute(select(ApiConnection).where(ApiConnection.user_id == user.id).order_by(ApiConnection.name))).scalars()
    )


async def get_owned(db: AsyncSession, user: User, conn_id) -> ApiConnection:
    try:
        uid = conn_id if isinstance(conn_id, uuid.UUID) else uuid.UUID(str(conn_id))
    except (TypeError, ValueError) as exc:
        raise LookupError("API connection not found.") from exc
    row = await db.get(ApiConnection, uid)
    if row is None or row.user_id != user.id:
        raise LookupError("API connection not found.")
    return row


async def _unique_slug(db: AsyncSession, user: User, base: str, exclude=None) -> str:
    slug, n = base, 2
    while True:
        q = select(ApiConnection.id).where(ApiConnection.user_id == user.id, ApiConnection.slug == slug)
        found = (await db.execute(q)).scalar()
        if found is None or found == exclude:
            return slug
        slug = f"{base[:46]}-{n}"
        n += 1


async def save(db: AsyncSession, user: User, body: dict, row: ApiConnection | None = None) -> ApiConnection:
    """Create (row is None) or update a connection. The auth value is only changed when one is sent."""
    from app.connectors.urlsafety import UnsafeUrl, validate_public_url

    creating = row is None
    if creating:
        count = (await db.execute(select(func.count()).select_from(ApiConnection).where(ApiConnection.user_id == user.id))).scalar()
        if int(count or 0) >= MAX_CONNECTIONS:
            raise ApiError(f"You can have up to {MAX_CONNECTIONS} API connections.")
        row = ApiConnection(user_id=user.id, allowed_methods=["GET"], agent_ids=[])
    if creating or "name" in body:
        name = _text(body.get("name"), 80)
        if not name:
            raise ApiError("Give the API a name.")
        row.name = name
        row.slug = await _unique_slug(db, user, slugify(name), exclude=None if creating else row.id)
    if creating or "base_url" in body:
        url = clean_base_url(body.get("base_url"))
        try:
            await validate_public_url(url)
        except UnsafeUrl as exc:
            raise ApiError(str(exc)) from exc
        row.base_url = url
    if "description" in body:
        row.description = _text(body.get("description"), 1000)
    if "auth_header" in body:
        row.auth_header = clean_header_name(body.get("auth_header"))
    if "auth_value" in body:
        value = str(body.get("auth_value") or "").strip()
        if len(value) > 4000:
            raise ApiError("The auth value is too long.")
        row.auth_value_enc = encrypt(value) if value else None
    if creating or "allowed_methods" in body:
        row.allowed_methods = clean_methods(body.get("allowed_methods"))
    if "agent_ids" in body:
        row.agent_ids = await _check_agents(db, user, body.get("agent_ids") or [])
    if row.auth_value_enc and not row.auth_header:
        row.auth_header = "Authorization"
    if creating:
        db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def for_agent(db: AsyncSession, user: User, agent: Any = None, only: list | None = None) -> dict[str, ApiConnection]:
    """The connections this agent may use, by slug. `only` (a workflow step's choice) narrows them further."""
    if db is None or user is None:
        return {}
    rows = await list_for(db, user)
    agent_id = str(getattr(agent, "id", "") or "")
    out = {}
    for row in rows:
        allowed = [str(a) for a in (row.agent_ids or [])]
        if allowed and agent_id not in allowed:
            continue
        if only is not None and row.slug not in only and str(row.id) not in only:
            continue
        out[row.slug] = row
    return out


# ---------------------------------------------------------------- requests


def build_url(conn: ApiConnection, path: str, query: dict | None = None) -> str:
    """base_url + path, refusing anything that leaves the base URL's host or path."""
    path = str(path or "").strip()
    if "://" in path or path.startswith("//") or "\\" in path:
        raise ApiError("Give a path under the API's base URL, not a full URL.")
    if any(seg in ("..", ".") for seg in path.split("?")[0].split("/")):
        raise ApiError("The path can't contain . or .. segments.")
    if "?" in path:
        path, extra = path.split("?", 1)
        query = {**dict(_pairs(extra)), **(query or {})}
    if "#" in path:
        raise ApiError("The path can't have a fragment.")
    base = conn.base_url.rstrip("/")
    url = base + ("/" + path.lstrip("/") if path.strip("/") else "")
    b, u = urlparse(base), urlparse(url)
    if (u.scheme, u.hostname, u.port) != (b.scheme, b.hostname, b.port) or not (u.path or "/").startswith(b.path or ""):
        raise ApiError("That request would leave the API's base URL.")
    if query:
        flat = {str(k): v if isinstance(v, (str, int, float, bool)) else json.dumps(v) for k, v in query.items()}
        url += "?" + urlencode(flat, doseq=False)
    return url


def _pairs(qs: str):
    from urllib.parse import parse_qsl

    return parse_qsl(qs, keep_blank_values=True)


async def send(conn: ApiConnection, method: str, path: str = "/", query: dict | None = None, body: Any = None,
               headers: dict | None = None, *, transport=None) -> dict:  # fmt: skip
    """Make one request. Returns {status, ok, content_type, body} or raises ApiError for a refused request."""
    import httpx

    from app.connectors.urlsafety import UnsafeUrl, validate_public_url

    method = str(method or "GET").upper()
    if method not in (conn.allowed_methods or ["GET"]):
        raise ApiError(f"{conn.name} only allows {', '.join(conn.allowed_methods or ['GET'])}.")
    url = build_url(conn, path, query)
    if transport is None:
        try:
            await validate_public_url(url)
        except UnsafeUrl as exc:
            raise ApiError(str(exc)) from exc
    send_headers = {"User-Agent": "Lumio-Agent/1.0", "Accept": "application/json, text/plain;q=0.9, */*;q=0.5"}
    for k, v in (headers or {}).items():
        key = str(k).strip()
        if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", key) or key.lower() in _BLOCKED_HEADERS:
            continue
        if conn.auth_header and key.lower() == conn.auth_header.lower():
            continue
        send_headers[key] = str(v)[:2000]
    if conn.auth_header and conn.auth_value_enc:
        send_headers[conn.auth_header] = decrypt(conn.auth_value_enc) or ""
    content = None
    if body is not None and method not in READ_METHODS:
        if isinstance(body, (dict, list)):
            content = json.dumps(body).encode()
            send_headers.setdefault("Content-Type", "application/json")
        else:
            content = str(body).encode()
        if len(content) > MAX_BODY:
            raise ApiError("The request body is too large.")
    async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False, transport=transport) as client:
        try:
            async with client.stream(method, url, headers=send_headers, content=content) as resp:
                raw = b""
                async for chunk in resp.aiter_bytes():
                    raw += chunk
                    if len(raw) > MAX_RESPONSE:
                        raw = raw[:MAX_RESPONSE]
                        break
        except httpx.HTTPError as exc:
            raise ApiError(f"The request failed: {type(exc).__name__}") from exc
    ctype = resp.headers.get("content-type", "")
    text = raw.decode(resp.encoding or "utf-8", errors="replace")
    out: dict[str, Any] = {"status": resp.status_code, "ok": 200 <= resp.status_code < 300, "content_type": ctype.split(";")[0]}
    if 300 <= resp.status_code < 400 and resp.headers.get("location"):
        out["redirect_not_followed"] = resp.headers["location"][:500]
    if "json" in ctype:
        try:
            out["body"] = json.loads(text)
        except ValueError:
            out["body"] = text[:30000]
    else:
        out["body"] = text[:30000]
    return out
