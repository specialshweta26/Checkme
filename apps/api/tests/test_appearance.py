"""Appearance settings (app/account/appearance.py): only well-formed values are kept, and each user reads back
their own settings. The DB part runs against a real Postgres when CHECKME_TEST_DATABASE_URL is set."""

from __future__ import annotations

import os

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from app.account.appearance import MAX_IMAGE_CHARS, clean_appearance

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwABBAEAwS2OUAAAAABJRU5ErkJggg=="


def test_good_settings_are_kept():
    raw = {
        "size": 18,
        "radius": "round",
        "contrast": "strong",
        "mode": "auto",
        "borders": {"cards": False, "controls": True, "dividers": False, "frame": True},
        "theme": "custom-abc1",
        "fonts": {"title": "lora", "body": "inter", "mono": "jetbrains-mono"},
        "custom_themes": [
            {"id": "custom-abc1", "name": "Mine", "base": "sepia", "light": {"--bg": "#FAF4E9"}, "dark": {"--text": "#eeeeee"}}
        ],
        "background": {"kind": "image", "image": PNG},
    }
    out = clean_appearance(raw)
    assert out["size"] == 18 and out["radius"] == "round" and out["contrast"] == "strong" and out["mode"] == "auto"
    assert out["borders"] == raw["borders"]
    assert out["fonts"] == raw["fonts"]
    assert out["custom_themes"][0]["light"] == {"--bg": "#faf4e9"}
    assert out["background"] == {"kind": "image", "image": PNG}


def test_bad_values_are_dropped_not_stored():
    out = clean_appearance(
        {
            "size": 99,
            "radius": "huge",
            "contrast": 3,
            "mode": "sepia",
            "borders": {"cards": "no", "frame": False, "evil": True},
            "theme": "Bad Theme!",
            "fonts": {"body": "url(javascript:x)", "title": "lora", "other": "inter"},
            "custom_themes": [
                {"id": "not-custom", "light": {}},
                {"id": "custom-x", "name": "", "light": {"--bg": "red", "bg": "#ffffff", "--ok": "#00ff00;}"}, "dark": "x"},
                {"id": "custom-x", "name": "dupe"},
            ],
            "background": {"kind": "image", "image": "javascript:alert(1)"},
            "extra": "dropped",
        }
    )
    assert out["size"] == 28  # clamped into 12–28
    assert "radius" not in out and "contrast" not in out and "mode" not in out and "theme" not in out
    assert out["borders"] == {"frame": False}
    assert out["fonts"] == {"title": "lora"}
    assert out["custom_themes"] == [{"id": "custom-x", "name": "Custom theme", "base": "classic", "light": {}, "dark": {}}]
    assert out["background"] == {"kind": "mesh"}  # an image setting with no usable picture falls back
    assert "extra" not in out
    assert clean_appearance("nope") == {}
    assert clean_appearance({"size": True}) == {}


def test_size_is_clamped_low_and_rounded():
    assert clean_appearance({"size": 3})["size"] == 12
    assert clean_appearance({"size": 16.6})["size"] == 17


def test_oversized_picture_is_refused():
    with pytest.raises(HTTPException) as err:
        clean_appearance({"background": {"kind": "image", "image": "data:image/png;base64," + "A" * MAX_IMAGE_CHARS}})
    assert err.value.status_code == 413


# --- against Postgres -------------------------------------------------------------------------------------------

db_only = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")


@pytest.fixture
async def db_factory():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.models import Base

    engine = create_async_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS appearance JSONB DEFAULT '{}'::jsonb"))
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _user(factory):
    import uuid

    from app.models import User

    async with factory() as db:
        user = User(email=f"{uuid.uuid4().hex[:8]}@users.test", display_name="T", primary_provider="google")
        db.add(user)
        await db.commit()
        return user


def _client(factory, user):
    from app.account.appearance import router
    from app.db import get_db
    from app.deps import current_user

    app = FastAPI()
    app.include_router(router, prefix="/api")

    async def db_dep():
        async with factory() as db:
            yield db

    app.dependency_overrides[get_db] = db_dep
    app.dependency_overrides[current_user] = lambda: user
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app.test")


@db_only
async def test_settings_are_saved_per_user(db_factory):
    alice, bob = await _user(db_factory), await _user(db_factory)
    async with _client(db_factory, alice) as c:
        empty = (await c.get("/api/me/appearance")).json()
        assert empty == {"user_id": str(alice.id), "settings": {}, "updated_at": None}
        put = await c.put("/api/me/appearance", json={"settings": {"size": 20, "radius": "none", "junk": 1}})
        assert put.status_code == 200
        assert put.json()["settings"] == {"size": 20, "radius": "none"} and put.json()["updated_at"]
        got = (await c.get("/api/me/appearance")).json()
        assert got["settings"] == {"size": 20, "radius": "none"}
    async with _client(db_factory, bob) as c:
        assert (await c.get("/api/me/appearance")).json()["settings"] == {}  # Bob never sees Alice's settings
        await c.put("/api/me/appearance", json={"settings": {"mode": "dark"}})
    async with _client(db_factory, alice) as c:
        assert (await c.get("/api/me/appearance")).json()["settings"] == {"size": 20, "radius": "none"}


@db_only
async def test_put_replaces_and_refuses_a_huge_picture(db_factory):
    user = await _user(db_factory)
    async with _client(db_factory, user) as c:
        await c.put("/api/me/appearance", json={"settings": {"size": 20, "contrast": "strong"}})
        await c.put("/api/me/appearance", json={"settings": {"size": 14}})
        assert (await c.get("/api/me/appearance")).json()["settings"] == {"size": 14}
        big = "data:image/png;base64," + "A" * (MAX_IMAGE_CHARS + 10)
        res = await c.put("/api/me/appearance", json={"settings": {"background": {"kind": "image", "image": big}}})
        assert res.status_code == 413
        assert (await c.get("/api/me/appearance")).json()["settings"] == {"size": 14}
