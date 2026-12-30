from __future__ import annotations

import logging
import re
import secrets
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.providers import get_provider
from app.auth.tokens import invalidate, seed_access_token
from app.cache import get_redis
from app.config import get_settings
from app.connectors.service import ensure_builtin_connector, sync_in_background
from app.db import get_db
from app.deps import current_user, optional_user
from app.models import Account, AuthSession, Connector, User
from app.security import (
    OAUTH_COOKIE,
    SESSION_COOKIE,
    encrypt,
    issue_session_jwt,
    load_state,
    pkce_pair,
    session_expiry,
    sign_state,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])


def _web(path: str) -> str:
    return f"{get_settings().public_web_url}{path}"


# Desktop sign-in (docs/LLD.md "Desktop sign-in"): the app opens sign-in in the system browser with a one-time code
# only it knows; after the provider, the callback keeps a separate desktop session under that code for a few
# minutes, and the app claims it once and gets its own session cookie.
DESKTOP_CODE = re.compile(r"[A-Za-z0-9_-]{32,96}")
DESKTOP_TTL_S = 600


def _desktop_key(code: str) -> str:
    return f"desktop_signin:{code}"


def _session_cookie(resp, token: str) -> None:
    resp.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=get_settings().session_ttl_days * 86400,
        httponly=True,
        samesite="lax",
        secure=get_settings().secure_cookies,
        path="/",
    )


async def open_session(db: AsyncSession, user: User, user_agent: str, *, signed_in: bool = False) -> AuthSession:
    """Every session starts here, so two-step sign-in can't be missed. ``signed_in``: this browser already is."""
    from app.auth import two_step

    sess = AuthSession(user_id=user.id, expires_at=session_expiry(), user_agent=user_agent[:300],
                       needs_code=not signed_in and await two_step.is_on(db, user.id))  # fmt: skip
    db.add(sess)
    return sess


async def new_session(db: AsyncSession, request: Request, user: User, how: str = "") -> str:
    """A signed session token for ``user`` (committed). Also makes sure the platform connectors exist."""
    from app.admin import audit
    from app.connectors.platform import ensure_platform_connectors

    await ensure_platform_connectors(db, user)
    sess = await open_session(db, user, request.headers.get("user-agent", ""))
    audit.record(db, "sign_in", user.id, detail={"how": how or user.primary_provider}, request=request)
    await db.commit()
    return issue_session_jwt(user.id, sess.id, sess.expires_at)


async def desktop_handoff(db: AsyncSession, user: User, code: str) -> str:
    """Sign-in started from the desktop app: a session of its own waits under the app's code until the app claims it.
    Returns the page to show in the browser."""
    desk = await open_session(db, user, "Lumio desktop app")
    await db.commit()
    try:
        await get_redis().set(_desktop_key(code), issue_session_jwt(user.id, desk.id, desk.expires_at).encode(), ex=DESKTOP_TTL_S)
        return "/desktop-signed-in"
    except Exception as exc:  # noqa: BLE001
        log.warning("desktop sign-in handoff not stored: %s", type(exc).__name__)
        return "/desktop-signed-in?error=handoff"


@router.get("/status")
async def oauth_status():
    from app.auth import access, mailer, sso

    s = get_settings()
    return {
        "google": bool(s.google_client_id),
        "microsoft": bool(s.microsoft_client_id),
        "email": bool(s.email_login and mailer.configured()),
        "sso": bool(sso.connections()),
        "signup": access.mode(),
        "dev_login": s.dev_login_enabled,
        "public_web_url": s.public_web_url,
    }


DEV_EMAIL = "demo@lumio.local"


@router.post("/dev/login")
async def dev_login(request: Request, db: AsyncSession = Depends(get_db)):
    """Local development only: sign in as the local demo account, creating it the first time. There is no password;
    it answers 404 unless DEV_LOGIN is on and PUBLIC_WEB_URL is a local address (Settings.dev_login_enabled)."""
    if not get_settings().dev_login_enabled:
        raise HTTPException(404, "Not Found")
    user = (
        await db.execute(select(User).where(User.primary_provider == "dev", User.email == DEV_EMAIL).limit(1))
    ).scalar_one_or_none()
    if user is None:
        user = User(email=DEV_EMAIL, display_name="Demo user", primary_provider="dev", timezone="Asia/Kolkata")
        db.add(user)
        await db.flush()
    from app.connectors.platform import ensure_platform_connectors

    await ensure_platform_connectors(db, user)
    sess = await open_session(db, user, request.headers.get("user-agent", ""))
    await db.commit()
    resp = RedirectResponse(_web("/chat"), status_code=303)
    _session_cookie(resp, issue_session_jwt(user.id, sess.id, sess.expires_at))
    return resp


@router.get("/{provider}/login")
async def login(provider: str, request: Request, mode: str = "signin", desktop: str = "", user: User | None = Depends(optional_user)):
    try:
        p = get_provider(provider)
    except KeyError:
        raise HTTPException(404, "Unknown provider")
    if not p.client_id:
        needed = "GOOGLE_CLIENT_ID" if provider == "google" else "MICROSOFT_CLIENT_ID"
        raise HTTPException(
            500,
            f"{provider} OAuth is not configured on the server. Set {needed} on the checkme-api service (not only the env group), then redeploy checkme-api.",
        )
    if mode == "link" and user is None:
        return RedirectResponse(_web("/login?error=signin_required"))
    if desktop and (mode != "signin" or not DESKTOP_CODE.fullmatch(desktop)):
        return RedirectResponse(_web("/login?error=invalid_state"))
    state = secrets.token_urlsafe(24)
    verifier, challenge = pkce_pair()
    cookie = sign_state(
        {"state": state, "verifier": verifier, "provider": provider, "mode": mode, "link_user": str(user.id) if user and mode == "link" else None,
         "desktop": desktop or None}
    )
    if provider == "google" and mode == "link" and request.query_params.get("watch") in ("drive","sheets"):
        from dataclasses import replace
        scopes = ("https://www.googleapis.com/auth/drive.metadata.readonly",)
        if request.query_params["watch"] == "sheets":
            scopes += ("https://www.googleapis.com/auth/spreadsheets.readonly",)
        p = replace(p,scopes=p.scopes + scopes)
    resp = RedirectResponse(p.authorization_url(state, challenge))
    resp.set_cookie(
        OAUTH_COOKIE, cookie, max_age=600, httponly=True, samesite="lax", secure=get_settings().secure_cookies, path="/"
    )
    return resp


@router.get("/{provider}/callback")
async def callback(
    provider: str,
    request: Request,
    background: BackgroundTasks,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    if error:
        return RedirectResponse(_web(f"/login?error={error}"))
    saved = load_state(request.cookies.get(OAUTH_COOKIE, ""))
    if not saved or not code or saved.get("state") != state or saved.get("provider") != provider:
        return RedirectResponse(_web("/login?error=invalid_state"))
    here = await optional_user(request, db)
    signed_in_as = here.id if here else None
    p = get_provider(provider)
    try:
        tokens = await p.exchange_code(code, saved["verifier"])
        info = await p.userinfo(tokens["access_token"])
    except Exception as exc:  # noqa: BLE001
        log.warning("oauth callback failed: %s", exc)
        text = str(exc)
        if "AADSTS7000215" in text or "Invalid client secret" in text:
            return RedirectResponse(_web("/login?error=bad_client_secret"))
        if "AADSTS700016" in text or "unauthorized_client" in text:
            return RedirectResponse(_web("/login?error=bad_redirect_uri"))
        return RedirectResponse(_web("/login?error=oauth_failed"))

    account = (
        await db.execute(select(Account).where(Account.provider == provider, Account.subject == info["subject"]))
    ).scalar_one_or_none()

    if saved.get("mode") == "link":
        user = await db.get(User, uuid.UUID(saved["link_user"])) if saved.get("link_user") else None
        if user is None:
            return RedirectResponse(_web("/login?error=signin_required"))
        if account and account.user_id != user.id:
            return RedirectResponse(_web("/connectors?error=account_linked_elsewhere"))
    else:
        user = await db.get(User, account.user_id) if account else None
        if user is None:
            from app.auth.access import may_sign_up_db

            if not await may_sign_up_db(db, info["email"]):
                return RedirectResponse(_web("/login?error=signup_closed"))
            # No auto-merge by email: a matching email on another provider must be linked explicitly.
            user = User(
                email=info["email"],
                display_name=info["name"],
                primary_provider=provider,
                timezone="Asia/Kolkata",
            )
            db.add(user)
            await db.flush()

    if account is None:
        account = Account(user_id=user.id, provider=provider, subject=info["subject"], email=info["email"])
        db.add(account)
    account.email = info["email"]
    account.scopes = tokens.get("scope", " ".join(p.scopes))
    if tokens.get("refresh_token"):
        account.refresh_token_enc = encrypt(tokens["refresh_token"])
    await db.flush()

    connector = await ensure_builtin_connector(db, user, account)
    from app.connectors.platform import ensure_platform_connectors

    await ensure_platform_connectors(db, user)
    if user.suspended_at is not None and saved.get("mode") != "link":
        await db.rollback()
        return RedirectResponse(_web("/login?error=suspended"))
    sess = await open_session(db, user, request.headers.get("user-agent", ""), signed_in=saved.get("mode") == "link" and signed_in_as == user.id)
    from app.admin import audit

    audit.record(db, "sign_in" if saved.get("mode") != "link" else "connect_mailbox", user.id,
                 detail={"how": provider}, request=request)  # fmt: skip
    await db.commit()

    await invalidate(account_id=account.id)
    await seed_access_token(account.id, tokens["access_token"], int(tokens.get("expires_in", 3600)))
    background.add_task(sync_in_background, connector.id, True)

    target = "/connectors?linked=1" if saved.get("mode") == "link" else "/chat"
    code = saved.get("desktop") or ""
    if code and saved.get("mode") == "signin" and DESKTOP_CODE.fullmatch(code):
        target = await desktop_handoff(db, user, code)
    resp = RedirectResponse(_web(target))
    resp.delete_cookie(OAUTH_COOKIE, path="/")
    _session_cookie(resp, issue_session_jwt(user.id, sess.id, sess.expires_at))
    return resp


class DesktopClaimIn(BaseModel):
    code: str


@router.post("/desktop/claim")
async def desktop_claim(body: DesktopClaimIn):
    """The desktop app collects the session its sign-in left under its one-time code. Single use; {"ok": false,
    "pending": true} until the sign-in in the browser has finished."""
    code = (body.code or "").strip()
    if not DESKTOP_CODE.fullmatch(code):
        raise HTTPException(400, "bad code")
    try:
        r = get_redis()
        async with r.pipeline(transaction=True) as pipe:
            token, _ = await pipe.get(_desktop_key(code)).delete(_desktop_key(code)).execute()
    except Exception as exc:  # noqa: BLE001
        log.warning("desktop sign-in claim failed: %s", type(exc).__name__)
        raise HTTPException(503, "Sign-in is not reachable right now. Try again.") from None
    if not token:
        return {"ok": False, "pending": True}
    resp = JSONResponse({"ok": True})
    _session_cookie(resp, token.decode() if isinstance(token, bytes) else str(token))
    return resp


@router.post("/logout")
async def logout(request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    sid = getattr(request.state, "auth_session_id", None)
    if sid:
        sess = await db.get(AuthSession, sid)
        if sess:
            sess.revoked = True
            await db.commit()
        try:
            await get_redis().set(f"revoked:{sid}", b"1", ex=get_settings().session_ttl_days * 86400)
        except Exception:  # noqa: BLE001
            pass
    resp = RedirectResponse(_web("/"), status_code=303)
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


me_router = APIRouter(tags=["me"])


@me_router.get("/me")
async def me(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from app.desktop.agent import status as desktop_status

    conns = (await db.execute(select(Connector).where(Connector.user_id == user.id))).scalars().all()
    accounts = (await db.execute(select(Account).where(Account.user_id == user.id))).scalars().all()
    from app.auth import access

    from app.privacy import service as privacy

    admin = access.is_admin(user)
    return {
        "user_id": str(user.id),
        "email": user.email,
        "name": user.display_name,
        "primary_provider": user.primary_provider,
        "timezone": user.timezone,
        "admin": admin,
        "admin_setup": not admin and await access.may_claim_admin(db, user),
        "accounts": [{"provider": a.provider, "email": a.email} for a in accounts],
        "connectors": [
            {"id": str(c.id), "name": c.alias or c.name, "slug": c.slug, "provider": c.provider, "health": c.health, "enabled": c.enabled}
            for c in conns
        ],
        "desktop": await desktop_status(db, user),
        "consent_needed": await privacy.consent_needed(db, user),
        "two_step_needed": admin and await access.admin_needs_two_step(db, user),
    }


@me_router.patch("/me")
async def update_me(body: dict, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from zoneinfo import ZoneInfo

    tz = body.get("timezone")
    if tz:
        try:
            ZoneInfo(tz)
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "Unknown timezone")
        user.timezone = tz
    await db.commit()
    return {"ok": True}


@me_router.get("/me/usage")
async def my_usage(days: int = 7, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """What this user used: per day and feature, model tokens, searches and computer starts, with cost where models
    are priced (MODEL_PRICES), and today's background budget."""
    from datetime import timedelta

    from app.agent import meter

    since = meter._today() - timedelta(days=max(1, min(days, 90)) - 1)
    rows = await meter.usage_rows(db, user.id, since)
    totals: dict = {}
    for r in rows:
        t = totals.setdefault(r["feature"], {"calls": 0, "input": 0, "cached": 0, "output": 0, "cost_usd": 0.0, "searches": 0, "computer_starts": 0})
        if r["model"] == "search":
            t["searches"] += int(r["units"])
        elif r["model"] == "computer:starts":
            t["computer_starts"] += int(r["units"])
        elif r["model"].startswith(("triage:", "compress:")):
            continue  # counted below, not model usage
        else:
            for k in ("calls", "input", "cached", "output"):
                t[k] += r[k]
            t["cost_usd"] += r["cost_usd"] or 0
    priced = any(r["cost_usd"] is not None for r in rows)
    triage = {"rule": 0, "small": 0, "full": 0}
    for r in rows:
        if r["model"].startswith("triage:"):
            triage[r["model"].split(":", 1)[1]] = triage.get(r["model"].split(":", 1)[1], 0) + int(r["units"])
    # Tool output compressed before the model read it (app/agent/compress): tokens saved, priced at the model's input rate.
    compression = {"tokens_saved": 0, "usd_saved": 0.0, "events": 0}
    for r in rows:
        if r["model"].startswith("compress:"):
            saved = int(r["units"])
            compression["tokens_saved"] += saved
            compression["events"] += r["calls"]
            usd = meter.cost_of(r["model"].split(":", 1)[1], saved, 0, 0)
            compression["usd_saved"] += usd or 0.0
    compression["usd_saved"] = round(compression["usd_saved"], 4)
    return {
        "triage": triage,
        "compression": compression,
        "drafts": await draft_edits(db, user.id),
        "since": since.isoformat(), "rows": rows, "by_feature": totals, "priced": priced,
        "background_today": await meter.background_spend(db, user.id),
        "over_budget": await meter.over_budget(db, user.id),
    }


async def draft_edits(db: AsyncSession, user_id, weeks: int = 8) -> list[dict]:
    """Per week, the replies sent from the inbox: as drafted, lightly edited, or rewritten (how much the user changed
    the assistant's draft). Fewer rewrites over time means the drafts are learning the user's style."""
    from datetime import datetime, timedelta, timezone

    from app.models import InboxItem

    since = datetime.now(timezone.utc) - timedelta(weeks=weeks)
    rows = (await db.execute(select(InboxItem.sent_at, InboxItem.sent_similarity).where(
        InboxItem.user_id == user_id, InboxItem.sent_at >= since, InboxItem.sent_similarity.is_not(None)))).all()
    weeks_out: dict[str, dict] = {}
    for sent_at, sim in rows:
        monday = (sent_at - timedelta(days=sent_at.weekday())).date().isoformat()
        w = weeks_out.setdefault(monday, {"week": monday, "unchanged": 0, "light": 0, "rewritten": 0})
        w["unchanged" if sim >= 0.97 else "light" if sim >= 0.7 else "rewritten"] += 1
    return [weeks_out[k] for k in sorted(weeks_out)]
