"""A saved sign-in this server's key can't open: its owner is asked to reconnect, and reconnecting works."""

from __future__ import annotations

import base64
import hashlib
import os
import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")

OLD = Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"a key from before").digest())).encrypt(b'{"access_token": "x"}').decode()


@pytest.fixture
async def env(monkeypatch):
    import httpx
    from fastapi import FastAPI
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.auth import tokens
    from app.connectors import routes
    from app.db import get_db
    from app.deps import current_user
    from app.models import Account, Base, Connector, User
    from app.security import encrypt

    engine = create_async_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    tag = uuid.uuid4().hex[:8]
    async with factory() as db:
        user = User(email=f"locked-{tag}@example.com", display_name="Ana", primary_provider="email")
        db.add(user)
        await db.flush()
        google = Account(user_id=user.id, provider="google", subject=f"g{tag}", email="a@example.com", refresh_token_enc=OLD)
        ms = Account(user_id=user.id, provider="microsoft", subject=f"m{tag}", email="a@example.com", refresh_token_enc=encrypt("fine"))
        db.add_all([google, ms])
        await db.flush()
        from datetime import datetime, timezone

        def row(slug, **kw):
            return Connector(user_id=user.id, slug=slug, name=slug, health="ok", last_synced_at=datetime.now(timezone.utc), **kw)

        db.add_all([
            row("gmail", kind="builtin", provider="gmail", account_id=google.id),
            row("outlook", kind="builtin", provider="outlook", account_id=ms.id),
            row("oauth", kind="mcp", provider="mcp", auth_type="oauth", server_url="https://mcp.example.com", credentials_enc=OLD),
            row("key", kind="mcp", provider="mcp", auth_type="bearer", server_url="https://mcp.example.com", credentials_enc=OLD),
            row("open", kind="mcp", provider="mcp", auth_type="none", server_url="https://mcp.example.com"),
            row("good", kind="mcp", provider="mcp", auth_type="bearer", server_url="https://mcp.example.com", credentials_enc=encrypt("{}")),
            row("laptop", kind="builtin", provider="local", auth_type="platform", credentials_enc=OLD),
        ])  # fmt: skip
        await db.commit()

    async def db_dep():
        async with factory() as ses:
            yield ses

    async def nothing(*a, **k):
        return None

    async def uncached(key, refresher):
        return (await refresher())[0]

    monkeypatch.setattr(routes, "ensure_platform_connectors", nothing)
    monkeypatch.setattr(tokens, "SessionLocal", factory)
    monkeypatch.setattr(tokens, "_cached_or_refresh", uncached)
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.dependency_overrides[get_db] = db_dep
    app.dependency_overrides[current_user] = lambda: user
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    path = routes.router.prefix

    async def rows():
        found = (await client.get(f"/api{path}")).json()["connectors"]
        return {c["slug"]: c for c in found}

    async def stored(slug):
        from sqlalchemy import select

        async with factory() as ses:
            return (await ses.execute(select(Connector).where(Connector.user_id == user.id, Connector.slug == slug))).scalar_one()

    from types import SimpleNamespace

    yield SimpleNamespace(client=client, rows=rows, stored=stored, factory=factory, google=google, path=f"/api{path}")
    await client.aclose()
    async with factory() as ses:
        await ses.execute(text("DELETE FROM users WHERE id = :i"), {"i": user.id})
        await ses.commit()
    await engine.dispose()


async def test_only_what_the_owner_must_reconnect_is_marked(env):
    from app.security import LOCKED

    found = await env.rows()
    assert {s for s, c in found.items() if c["health"] == "auth_expired"} == {"gmail", "oauth", "key"}
    assert found["gmail"]["health_detail"] == LOCKED
    assert "credentials" not in str(found) and OLD not in str(found)


async def test_the_mark_goes_when_it_can_be_read_again_but_another_reason_stays(env):
    from app.models import Account, Connector
    from app.security import encrypt

    await env.rows()
    async with env.factory() as db:
        (await db.get(Account, env.google.id)).refresh_token_enc = encrypt("new")
        good = await env.stored("good")
        other = await db.get(Connector, good.id)
        other.health, other.health_detail = "auth_expired", "the server said no"
        await db.commit()
    found = await env.rows()
    assert found["gmail"]["health"] == "ok" and found["gmail"]["health_detail"] == ""
    assert found["good"]["health"] == "auth_expired"


async def test_using_one_marks_it_without_opening_the_page(env):
    from app.auth.tokens import ReauthRequired, account_access_token, mcp_access_token
    from app.connectors.runtime import RuntimeConnector
    from app.connectors.service import sync_connector
    from app.models import Connector

    with pytest.raises(ReauthRequired):
        await account_access_token(env.google.id)
    assert (await env.stored("gmail")).health == "auth_expired"
    with pytest.raises(ReauthRequired):
        await mcp_access_token((await env.stored("oauth")).id)
    assert (await env.stored("oauth")).health == "auth_expired"
    key = await env.stored("key")
    with pytest.raises(ReauthRequired):  # never called without its key
        await RuntimeConnector(key).call("anything", {})
    async with env.factory() as db:
        with pytest.raises(ReauthRequired):
            await sync_connector(db, await db.get(Connector, key.id))
    assert (await env.stored("key")).health == "auth_expired"


async def test_signing_in_again_registers_the_app_again(env, monkeypatch):
    from app.connectors import routes

    async def discover(url):
        return {"authorization_endpoint": "https://mcp.example.com/auth", "token_endpoint": "https://mcp.example.com/token",
                "registration_endpoint": "https://mcp.example.com/register"}  # fmt: skip

    async def register(url):
        return {"client_id": "fresh-client"}

    async def stash(payload):
        assert payload["client_id"] == "fresh-client"
        return "state"

    monkeypatch.setattr(routes, "discover_auth", discover)
    monkeypatch.setattr(routes, "register_client", register)
    monkeypatch.setattr(routes, "_stash_oauth", stash)
    out = await env.client.get(f"{env.path}/{(await env.stored('oauth')).id}/oauth/start")
    assert out.status_code == 302 and "fresh-client" in out.headers["location"]
