"""Two-step sign-in, the privacy notice and consent, requests, the kept log and the breach register
(docs/PRIVACY.md). Against Postgres."""

from __future__ import annotations

import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

URL = os.environ.get("CHECKME_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="CHECKME_TEST_DATABASE_URL not set")

PW = "correct horse battery"


@pytest.fixture
async def env(monkeypatch):
    import httpx
    from fastapi import Depends, FastAPI
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import app.cache as cache
    from app.account import routes as account_routes
    from app.admin import routes as admin_routes
    from app.auth import email as email_routes
    from app.auth import mailer, routes
    from app.config import get_settings
    from app.db import get_db
    from app.deps import current_user
    from app.auth import two_step
    from app.models import Base, User
    from app.privacy import incidents, service
    from app.privacy import routes as privacy_routes

    engine = create_async_engine(URL)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS suspended_at TIMESTAMPTZ"))
        await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS admin_since TIMESTAMPTZ"))
        for t in ("privacy_settings", "privacy_notices", "incidents", "retained_events"):
            await conn.execute(text(f"DELETE FROM {t}"))
        for c in ("consent_version INTEGER NOT NULL DEFAULT 0", "consent_withdrawn_at TIMESTAMPTZ"):
            await conn.execute(text(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {c}"))
        await conn.execute(text("ALTER TABLE auth_sessions ADD COLUMN IF NOT EXISTS needs_code BOOLEAN NOT NULL DEFAULT false"))
    service.forget_cache()
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def db():
        async with factory() as s:
            yield s

    sent: list[dict] = []

    async def send(to, subject, body, page):
        sent.append({"to": to, "subject": subject, "text": body})
        return True

    async def never_limited(key, limit, window_s):
        return False

    def no_redis():
        raise RuntimeError("no redis in this test")

    monkeypatch.setattr(cache, "get_redis", no_redis)
    monkeypatch.setattr(mailer, "send", send)
    monkeypatch.setattr(mailer, "configured", lambda: True)
    monkeypatch.setattr(email_routes, "_limited", never_limited)
    s = get_settings()
    tag = uuid.uuid4().hex[:8]
    admin_email = f"boss-{tag}@example.com"
    monkeypatch.setattr(s, "admin_emails", admin_email)
    monkeypatch.setattr(s, "signup_mode", "open")
    monkeypatch.setattr(s, "signup_allow", "")
    app = FastAPI()
    for r in (two_step.router, privacy_routes.router, privacy_routes.admin, account_routes.router, email_routes.router, routes.router, routes.me_router, admin_routes.router, admin_routes.me_router):
        app.include_router(r, prefix="/api")
    @app.get("/api/work")
    async def work(user: User = Depends(current_user)):
        return {"ok": True}

    async def no_outside(db, user):
        return {}

    monkeypatch.setattr(account_routes, "_outside_copies", no_outside)
    monkeypatch.setattr(incidents, "start_telling", lambda f, i: told.append(i))
    told: list = []
    app.dependency_overrides[get_db] = db
    emails = [admin_email]
    domain = f"team-{tag}.org"

    async def account(c, email):
        emails.append(email)
        r = await c.post("/api/auth/email/signup", json={"email": email, "password": PW, "name": "T"})
        assert r.status_code == 200, r.text
        token = re.search(r"/verify-email\?token=(\S+)", sent[-1]["text"]).group(1)
        r = await c.post("/api/auth/email/verify", json={"token": token})
        assert r.status_code == 200, r.text
        return r

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as admin, \
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as other:  # fmt: skip
        await account(admin, admin_email)
        yield {"admin": admin, "other": other, "account": account, "s": s, "monkeypatch": monkeypatch, "sent": sent,
               "domain": domain, "emails": emails, "factory": factory, "admin_email": admin_email, "told": told}  # fmt: skip
    service.forget_cache()
    async with factory() as ses:
        for t in ("privacy_settings", "privacy_notices", "incidents", "retained_events"):
            await ses.execute(text(f"DELETE FROM {t}"))
        for e in emails:
            await ses.execute(text("DELETE FROM users WHERE email = :e"), {"e": e})
            await ses.execute(text("DELETE FROM password_logins WHERE email = :e"), {"e": e})
        await ses.execute(text("DELETE FROM signup_invites WHERE value LIKE :d"), {"d": f"%{domain}"})
        await ses.commit()
    await engine.dispose()



COMPANY = {"company": "Acme Pvt Ltd", "address": "1 MG Road, Pune", "contact_name": "Asha", "contact_email": "privacy@acme.test", "regions": "Singapore"}


def code(key: str, ahead: int = 0) -> str:
    from app.auth import two_step

    return two_step.code_at(key.replace(" ", ""), int(time.time() // 30) + ahead)


async def turn_on(c) -> tuple[str, list[str]]:
    r = (await c.post("/api/auth/two-step/start")).json()
    assert r["qr"].startswith("data:image/svg+xml") and r["link"].startswith("otpauth://totp/Lumio")
    assert (await c.post("/api/auth/two-step/confirm", json={"code": "000000"})).status_code == 400
    done = await c.post("/api/auth/two-step/confirm", json={"code": code(r["key"], -1)})
    assert done.status_code == 200, done.text
    return r["key"], done.json()["recovery_codes"]


async def sign_in(c, email):
    c.cookies.clear()
    r = await c.post("/api/auth/email/login", json={"email": email, "password": PW})
    assert r.status_code == 200, r.text


async def publish(env, **extra):
    a = env["admin"]
    assert (await a.post("/api/admin/privacy/settings", json=COMPANY)).status_code == 200
    draft = (await a.get("/api/admin/privacy")).json()["draft"]
    terms = re.sub(r"\[TO COMPLETE[^\]]*\]", "Indian law applies.", draft["terms"])
    assert (await a.post("/api/admin/privacy/settings", json={"draft_terms": terms})).status_code == 200
    r = await a.post("/api/admin/privacy/publish", json=extra)
    assert r.status_code == 200, r.text
    return r.json()["version"]


def test_codes_match_the_standard():
    """RFC 6238 appendix B, SHA-1, last six digits."""
    import base64

    from app.auth import two_step

    secret = base64.b32encode(b"12345678901234567890").decode()
    for at, want in ((59, "287082"), (1111111109, "081804"), (2000000000, "279037")):
        assert two_step.code_at(secret, at // 30) == want
    assert two_step.matching_counter(secret, "287082", 0, now=59) == 1
    assert two_step.matching_counter(secret, "287082", 1, now=59) is None  # already used


async def test_two_step_holds_every_new_session_until_the_code(env):
    c, email = env["other"], f"two-{uuid.uuid4().hex[:6]}@example.com"
    await env["account"](c, email)
    key, recovery = await turn_on(c)
    assert len(recovery) == 10 and (await c.get("/api/work")).status_code == 200
    await sign_in(c, email)
    assert (await c.get("/api/me")).status_code == 401 and (await c.get("/api/work")).status_code == 401
    assert (await c.get("/api/auth/two-step")).json()["pending"] is True
    assert (await c.post("/api/auth/two-step/off", json={"code": code(key)})).status_code == 401
    assert (await c.post("/api/auth/two-step/verify", json={"code": code(key, -1)})).status_code == 400  # used already
    assert (await c.post("/api/auth/two-step/verify", json={"code": code(key)})).status_code == 200
    assert (await c.get("/api/work")).status_code == 200
    # a recovery code works once, however it is typed
    await sign_in(c, email)
    assert (await c.post("/api/auth/two-step/verify", json={"code": recovery[0].lower().replace("-", " ")})).status_code == 200
    assert (await c.get("/api/auth/two-step")).json()["recovery_left"] == 9
    await sign_in(c, email)
    assert (await c.post("/api/auth/two-step/verify", json={"code": recovery[0]})).status_code == 400
    # five wrong ones lock it, even for a right one
    for _ in range(4):
        await c.post("/api/auth/two-step/verify", json={"code": "123"})
    assert (await c.post("/api/auth/two-step/verify", json={"code": recovery[1]})).status_code == 429
    # an admin lets them back in, and it's in the log
    users = (await env["admin"].get(f"/api/admin/users?q={email}")).json()
    assert users[0]["two_step"] is True
    assert (await env["admin"].post(f"/api/admin/users/{users[0]['id']}/two-step/reset")).status_code == 200
    await sign_in(c, email)
    assert (await c.get("/api/work")).status_code == 200
    log = {a["action"] for a in (await env["admin"].get("/api/admin/audit?days=1")).json()}
    assert {"two_step_on", "two_step_reset", "sign_in_locked"} <= log


async def test_admins_can_be_asked_for_two_step(env):
    a, c = env["admin"], env["other"]
    assert (await a.post("/api/admin/privacy/settings", json={"admins_need_two_step": True})).status_code == 400
    await turn_on(a)
    assert (await a.post("/api/admin/privacy/settings", json={"admins_need_two_step": True})).status_code == 200
    email = f"second-{uuid.uuid4().hex[:6]}@example.com"
    await env["account"](c, email)
    uid = (await a.get(f"/api/admin/users?q={email}")).json()[0]["id"]
    assert (await a.post(f"/api/admin/users/{uid}/admin", json={"admin": True})).status_code == 200
    assert (await c.get("/api/admin/overview")).status_code == 403 and (await c.get("/api/me")).json()["two_step_needed"] is True
    await turn_on(c)
    assert (await c.get("/api/admin/overview")).status_code == 200


async def test_nothing_is_asked_before_a_notice_and_everything_after(env):
    a, c = env["admin"], env["other"]
    email = f"reader-{uuid.uuid4().hex[:6]}@example.com"
    await env["account"](c, email)
    assert (await c.get("/api/privacy/notice")).json() == {"published": False}
    assert (await c.get("/api/me")).json()["consent_needed"] is False and (await c.get("/api/work")).status_code == 200
    assert (await a.post("/api/admin/privacy/publish", json={})).status_code == 400  # who the company is isn't filled in
    await a.post("/api/admin/privacy/settings", json=COMPANY)
    r = await a.post("/api/admin/privacy/publish", json={})
    assert r.status_code == 400 and "terms" in r.json()["detail"]  # a part only a lawyer can write
    v = await publish(env)
    note = (await c.get("/api/privacy/notice")).json()
    assert note["version"] == v == 1 and "Acme Pvt Ltd" in note["privacy"] and "TO COMPLETE" not in note["privacy"] + note["terms"]
    assert (await c.get("/api/work")).status_code == 403 and (await c.get("/api/me")).json()["consent_needed"] is True
    assert (await c.post("/api/privacy/accept", json={"version": 1, "adult": False})).status_code == 400
    assert (await c.post("/api/privacy/accept", json={"version": 7, "adult": True})).status_code == 409
    assert (await c.post("/api/privacy/accept", json={"version": 1, "adult": True})).status_code == 200
    assert (await c.get("/api/work")).status_code == 200
    # a small correction asks nobody; a real change asks everyone
    assert await publish(env, ask_again=False) == 2
    assert (await c.get("/api/work")).status_code == 200
    assert await publish(env, ask_again=True) == 3
    assert (await c.get("/api/work")).status_code == 403


async def test_withdrawing_stops_background_work_and_keeps_the_exits_open(env):
    from app.agent import meter
    from app.models import Goal, User, working

    c = env["other"]
    email = f"leaver-{uuid.uuid4().hex[:6]}@example.com"
    await env["account"](c, email)
    assert (await c.post("/api/privacy/withdraw")).status_code == 400  # no notice yet
    await publish(env)
    await c.post("/api/privacy/accept", json={"version": 1, "adult": True})
    async with env["factory"]() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        db.add(Goal(user_id=user.id, short_id="g1", text="walk", status="active"))
        await db.commit()
        due = select(Goal.id).where(Goal.user_id == user.id, working(Goal.user_id))
        assert len((await db.execute(due)).all()) == 1 and not await meter.over_user_cap(db, user)
        assert (await c.post("/api/privacy/withdraw")).status_code == 200
        await db.refresh(user)
        assert user.stopped and await meter.over_user_cap(db, user) and (await db.execute(due)).all() == []
    assert (await c.get("/api/work")).status_code == 403
    mine = (await c.get("/api/privacy/me")).json()
    assert mine["withdrawn"] and mine["consent"]["action"] == "withdrawn"
    assert (await c.get("/api/me/audit?days=1")).status_code == 200
    assert (await c.post("/api/privacy/requests", json={"kind": "complaint", "message": "too slow"})).status_code == 200
    assert (await c.post("/api/privacy/accept", json={"version": 1, "adult": True})).status_code == 200
    assert (await c.get("/api/work")).status_code == 200


async def test_requests_reach_the_contact_and_the_answer_reaches_the_person(env):
    a, c = env["admin"], env["other"]
    email = f"asker-{uuid.uuid4().hex[:6]}@example.com"
    await env["account"](c, email)
    await a.post("/api/admin/privacy/settings", json={**COMPANY, "answer_days": 10})
    assert (await c.post("/api/privacy/requests", json={"kind": "nonsense", "message": "x"})).status_code == 400
    r = (await c.post("/api/privacy/requests", json={"kind": "correct", "message": "My name is spelled wrong"})).json()
    assert env["sent"][-1]["to"] == "privacy@acme.test" and "spelled wrong" not in env["sent"][-1]["text"]
    row = next(x for x in (await a.get("/api/admin/privacy")).json()["requests"] if x["id"] == r["id"])
    assert row["email"] == email and row["status"] == "open"
    assert (await a.post(f"/api/admin/privacy/requests/{r['id']}/answer", json={"answer": "Fixed it."})).json()["emailed"]
    assert env["sent"][-1]["to"] == email and "Fixed it." in env["sent"][-1]["text"]
    assert (await c.get("/api/privacy/me")).json()["requests"][0]["answer"] == "Fixed it."
    assert (await c.get("/api/admin/privacy")).status_code == 404


async def test_a_deleted_account_leaves_only_a_nameless_log(env):
    from app.models import AuditEvent, RetainedEvent
    from app.privacy import service

    c = env["other"]
    email = f"gone-{uuid.uuid4().hex[:6]}@example.com"
    await env["account"](c, email)
    await publish(env)
    await c.post("/api/privacy/accept", json={"version": 1, "adult": True})
    assert (await c.post("/api/me/delete", json={"confirm": email})).status_code == 200
    async with env["factory"]() as db:
        kept = (await db.execute(select(RetainedEvent).where(RetainedEvent.person_key == service.person_key(email.upper())))).scalars().all()
        assert {"consent_accepted_v1", "account_deleted"} <= {k.action for k in kept}
        assert email not in " ".join(f"{k.person_key} {k.action}" for k in kept)
        user_id = (await db.execute(text("SELECT id FROM users WHERE email = :e"), {"e": env["admin_email"]})).scalar_one()
        old = datetime.now(timezone.utc) - timedelta(days=500)
        db.add_all([AuditEvent(user_id=user_id, action="old_thing", at=old), AuditEvent(user_id=user_id, action="admin_claimed", at=old)])
        kept[0].at = old
        await db.commit()
    assert await service.tidy(env["factory"]) >= 2
    async with env["factory"]() as db:
        left = {a for (a,) in (await db.execute(select(AuditEvent.action).where(AuditEvent.user_id == user_id))).all()}
        assert "admin_claimed" in left and "old_thing" not in left
        assert await db.get(RetainedEvent, kept[0].id) is None


async def test_the_breach_register_keeps_the_clock_and_tells_each_person_once(env):
    from app.privacy import incidents

    a, c = env["admin"], env["other"]
    email = f"hit-{uuid.uuid4().hex[:6]}@example.com"
    await env["account"](c, email)
    found = datetime.now(timezone.utc) - timedelta(hours=60)
    r = await a.post("/api/admin/privacy/incidents", json={"title": "Lost laptop", "found_at": found.isoformat(), "emails": [email.upper()]})
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["affected"] == 1 and row["report_due"].startswith((found + timedelta(hours=72)).isoformat()[:16])
    path = f"/api/admin/privacy/incidents/{row['id']}"
    assert (await a.post(f"{path}/tell")).status_code == 400  # what people are told isn't written yet
    say = {"what": "A laptop was lost.", "data_kinds": "Names", "consequences": "Unwanted mail", "measures": "Wiped it", "advice": "Watch for odd mail"}
    assert (await a.post(path, json=say)).status_code == 200
    assert (await a.post(f"{path}/tell")).json()["affected"] == 1 and len(env["told"]) == 1
    env["sent"].clear()
    for _ in range(2):  # a restart or a second click
        await incidents.tell_people(env["factory"], env["told"][0])
    assert [m["to"] for m in env["sent"]] == [email] and "Watch for odd mail" in env["sent"][0]["text"]
    assert (await a.post(path, json={"everyone": True})).status_code == 409
    async with env["factory"]() as db:  # one that failed can be tried again; the ones that worked aren't
        await db.execute(text("UPDATE incident_notices SET ok = false WHERE incident_id = :i"), {"i": row["id"]})
        await db.commit()
    assert (await a.post(f"{path}/tell")).json()["failed"] == 1
    await incidents.tell_people(env["factory"], env["told"][0])
    assert len(env["sent"]) == 2
    env["sent"].clear()
    assert await incidents.check(env["factory"]) == ["incident_soon"] and await incidents.check(env["factory"]) == []
    assert env["admin_email"] in [m["to"] for m in env["sent"]]
    assert "incident_overdue" in await incidents.check(env["factory"], datetime.now(timezone.utc) + timedelta(hours=20))
    report = (await a.get(f"{path}/report")).text
    assert "A laptop was lost." in report and "People told: 1 by email" in report
    assert (await a.post(f"{path}/mark", json={"step": "board_reported"})).json()["board_reported_at"]
    assert (await c.get(f"{path}/report")).status_code == 404
