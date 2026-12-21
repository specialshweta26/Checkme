"""The desktop sandbox and "use my computer" settings (docs/SANDBOX.md)."""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.agent.deep import shell_routing_hint
from app.desktop import agent as desktop
from app.desktop import prefs
from app.desktop.client import on_my_computer_from_web, reset_client_kind, reset_from_web, set_client_kind, set_from_web


def test_settings_default_to_sandbox_on_and_use_my_computer():
    out = prefs.clean_prefs(None)
    assert out["use_my_computer"] is True
    assert out["sandbox"]["enabled"] is True and out["sandbox"]["backend"] == "auto"
    assert "PATH" in out["sandbox"]["env"]


def test_bad_and_secret_values_are_dropped():
    out = prefs.clean_sandbox(
        {
            "backend": "chroot",
            "memory_mb": 10,
            "cpu_cores": 999,
            "cpu_seconds": "abc",
            "image": "--privileged",
            "env": ["PATH", "OPENAI_API_KEY", "GITHUB_TOKEN", "LD_PRELOAD", "bad name", "LANG", "LANG"],
            "network": "no",
        }
    )
    assert out["backend"] == "auto"
    assert out["memory_mb"] == prefs.MEMORY_MB[0] and out["cpu_cores"] == prefs.CPU_CORES[1]
    assert out["cpu_seconds"] is None
    assert out["image"] == prefs.DEFAULT_IMAGE
    assert out["env"] == ["PATH", "LANG"]
    assert out["network"] is True


def test_turning_the_sandbox_off_and_choosing_none_are_the_same():
    assert prefs.clean_sandbox({"enabled": False})["backend"] == "none"
    assert prefs.clean_sandbox({"backend": "none"})["enabled"] is False


async def test_shell_and_python_jobs_carry_the_policy_and_other_tools_do_not(monkeypatch):
    sent = []

    async def online(_uid):
        return True

    async def enqueue(_uid, tool, args):
        sent.append((tool, args))
        return "job"

    async def result(_job, _timeout):
        return {"ok": True}

    async def policy(_uid):
        return {"enabled": True, "backend": "os", "network": False}

    async def no_feature(_uid, _name):
        return False

    monkeypatch.setattr(desktop, "is_online", online)
    monkeypatch.setattr(desktop, "enqueue", enqueue)
    monkeypatch.setattr(desktop, "wait_result", result)
    monkeypatch.setattr(desktop, "has_feature", no_feature)
    monkeypatch.setattr(prefs, "sandbox_policy", policy)
    uid = uuid.uuid4()
    await desktop.call_local(uid, "exec", {"command": "ls"})
    await desktop.call_local(uid, "run_code", {"code": "print(1)"})
    await desktop.call_local(uid, "list_dir", {"path": "~"})
    assert sent[0][1]["sandbox"]["network"] is False
    assert sent[1][1]["sandbox"]["backend"] == "os"
    assert "sandbox" not in sent[2][1]


def _patch_state(monkeypatch, *, use=True, sandbox=True, row=True, enabled=True, prefer="local", online=True, feature=True):
    async def load(_db, _uid):
        return prefs.clean_prefs({"use_my_computer": use, "sandbox": {"enabled": sandbox}})

    async def laptop(_db, _user):
        return SimpleNamespace(enabled=enabled) if row else None

    async def is_on(_uid):
        return online

    async def has(_uid, name):
        return feature and name == desktop.SANDBOX

    monkeypatch.setattr(prefs, "load_prefs", load)
    monkeypatch.setattr(desktop, "laptop_row", laptop)
    monkeypatch.setattr(desktop, "stored_prefer", lambda _row: prefer)
    monkeypatch.setattr(desktop, "is_online", is_on)
    monkeypatch.setattr(desktop, "has_feature", has)


@pytest.mark.parametrize(
    "state, expected",
    [
        ({}, True),
        ({"use": False}, False),
        ({"row": False}, False),
        ({"enabled": False}, False),
        ({"prefer": "cloud"}, False),
        ({"online": False}, False),
        ({"feature": False}, False),  # an older desktop app that can't sandbox
        ({"feature": False, "sandbox": False}, True),  # unless the user turned the sandbox off
    ],
)
async def test_when_a_website_chat_uses_my_computer(monkeypatch, state, expected):
    _patch_state(monkeypatch, **state)
    user = SimpleNamespace(id=uuid.uuid4())
    assert await prefs.use_my_computer(object(), user) is expected


async def test_website_screen_and_files_follow_the_same_rule(monkeypatch):
    _patch_state(monkeypatch)
    token = set_client_kind("web")
    try:
        assert await desktop.wants_local_computer(object(), SimpleNamespace(id=uuid.uuid4())) is True
        _patch_state(monkeypatch, online=False)
        assert await desktop.wants_local_computer(object(), SimpleNamespace(id=uuid.uuid4())) is False
        assert await desktop.wants_local_computer(None, SimpleNamespace(id=uuid.uuid4())) is False
    finally:
        reset_client_kind(token)


def _local():
    return SimpleNamespace(slug="laptop", provider="trusted_local")


def test_prompt_says_the_website_chat_works_on_the_users_computer():
    kind, web = set_client_kind("desktop"), set_from_web(True)
    try:
        hint = shell_routing_hint([_local()])
        assert "on the Lumio website" in hint and "own computer" in hint
        assert "sandbox" in hint
    finally:
        reset_from_web(web)
        reset_client_kind(kind)
    kind = set_client_kind("desktop")
    try:
        assert shell_routing_hint([_local()]).startswith("You are in the Lumio desktop app")
    finally:
        reset_client_kind(kind)


def test_background_jobs_from_a_website_turn_stay_on_the_cloud():
    from app.jobs.service import _client_kind

    kind, web = set_client_kind("desktop"), set_from_web(True)
    try:
        assert on_my_computer_from_web() is True
        assert _client_kind() == "web"
    finally:
        reset_from_web(web)
        reset_client_kind(kind)
    kind = set_client_kind("desktop")
    try:
        assert _client_kind() == "desktop"
    finally:
        reset_client_kind(kind)


URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")


@pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")
async def test_settings_are_saved_per_user_and_cleaned(monkeypatch):
    import httpx
    from fastapi import FastAPI
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.db import get_db
    from app.deps import current_user
    from app.models import Base, User

    engine = create_async_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
        for col in ("suspended_at TIMESTAMPTZ", "computer_prefs JSONB DEFAULT '{}'::jsonb"):
            await conn.execute(text(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {col}"))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    tag = uuid.uuid4().hex[:8]
    async with factory() as ses:
        ana = User(email=f"sbx-ana-{tag}@example.com", display_name="Ana", primary_provider="email")
        ben = User(email=f"sbx-ben-{tag}@example.com", display_name="Ben", primary_provider="email")
        ses.add_all([ana, ben])
        await ses.commit()

    async def not_paired(_db, _user):
        return {"paired": False, "online": False, "prefer": "", "hostname": ""}

    async def no_feature(_uid, _name):
        return False

    async def nobody_online(_uid):
        return False

    monkeypatch.setattr(desktop, "status", not_paired)
    monkeypatch.setattr(desktop, "has_feature", no_feature)
    monkeypatch.setattr(desktop, "is_online", nobody_online)

    def client_for(person):
        app = FastAPI()
        app.include_router(prefs.router, prefix="/api")

        async def db():
            async with factory() as ses:
                yield ses

        app.dependency_overrides[get_db] = db
        app.dependency_overrides[current_user] = lambda: person
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")

    async with client_for(ana) as a, client_for(ben) as b:
        first = (await a.get("/api/me/computer")).json()
        assert first["settings"]["use_my_computer"] is True and first["website_uses_computer"] is False
        saved = (
            await a.put(
                "/api/me/computer",
                json={"settings": {"use_my_computer": False, "sandbox": {"backend": "docker", "memory_mb": 512, "env": ["PATH", "AWS_SECRET_ACCESS_KEY"]}}},
            )
        ).json()
        assert saved["settings"]["use_my_computer"] is False
        assert saved["settings"]["sandbox"]["memory_mb"] == 512
        assert saved["settings"]["sandbox"]["env"] == ["PATH"]
        assert (await a.get("/api/me/computer")).json()["settings"]["sandbox"]["backend"] == "docker"
        assert (await b.get("/api/me/computer")).json()["settings"]["use_my_computer"] is True
    await engine.dispose()
