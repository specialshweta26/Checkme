"""Two-step sign-in with an authenticator app (docs/PRIVACY.md "Two-step sign-in").

A person who turned it on still signs in the usual way (Google, Microsoft, SSO, email). The session that gives them is
marked ``needs_code`` and counts as signed out everywhere (app/deps.py) until a code from their app, or one of their
recovery codes, is entered. That one place covers every way in, the desktop app included.

Codes are RFC 6238: SHA-1, 6 digits, 30 seconds, what every authenticator app reads. A code works once.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import struct
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user, optional_user
from app.models import AuthSession, TwoStepLogin, User
from app.security import SESSION_COOKIE, decrypt, encrypt

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth/two-step", tags=["auth"])

STEP_S = 30
MAX_FAILURES = 5
LOCK_MINUTES = 15
RECOVERY_CODES = 10
WRONG = "That code isn't right. Use the newest code in your app, and check that your phone's time is set automatically."


def code_at(secret: str, counter: int) -> str:
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    at = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[at:at + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def matching_counter(secret: str, code: str, after: int, now: float | None = None) -> int | None:
    """The time step this code belongs to, one step of clock drift either way; None when wrong or already used."""
    here = int((time.time() if now is None else now) // STEP_S)
    for counter in (here - 1, here, here + 1):
        if counter > after and hmac.compare_digest(code_at(secret, counter), code):
            return counter
    return None


def _plain(code: str) -> str:
    return "".join(c for c in (code or "").upper() if c.isascii() and c.isalnum())


def _hash(code: str) -> str:
    return hashlib.sha256(_plain(code).encode()).hexdigest()


def new_recovery_codes() -> list[str]:
    letters = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no look-alikes
    raw = ["".join(secrets.choice(letters) for _ in range(12)) for _ in range(RECOVERY_CODES)]
    return [f"{c[:4]}-{c[4:8]}-{c[8:]}" for c in raw]


async def is_on(db: AsyncSession, user_id) -> bool:
    row = await db.get(TwoStepLogin, user_id)
    return bool(row and row.confirmed_at)


async def _locked_row(db: AsyncSession, user_id) -> TwoStepLogin | None:
    return (await db.execute(select(TwoStepLogin).where(TwoStepLogin.user_id == user_id).with_for_update())).scalar_one_or_none()


async def check(db: AsyncSession, user: User, code: str, request: Request | None = None) -> str:
    """Accept one code or raise. Returns "app" or "recovery". Wrong ones are counted, and saved, before raising."""
    row = await _locked_row(db, user.id)
    if row is None or row.confirmed_at is None:
        raise HTTPException(400, "Two-step sign-in isn't on.")
    now = datetime.now(timezone.utc)
    if row.locked_until and row.locked_until > now:
        raise HTTPException(429, "Too many wrong codes. Wait 15 minutes and try again.")
    plain, how = _plain(code), ""
    secret = decrypt(row.secret_enc)
    if len(plain) == 6 and plain.isdigit() and secret:
        counter = matching_counter(secret, plain, row.last_counter or 0)
        if counter is not None:
            row.last_counter, how = counter, "app"
    elif (h := _hash(plain)) in (row.recovery_hash or []):
        row.recovery_hash, how = [x for x in row.recovery_hash if x != h], "recovery"
    if not how:
        from app.admin import audit

        row.failed_count = (row.failed_count or 0) + 1
        if row.failed_count >= MAX_FAILURES:
            row.locked_until, row.failed_count = now + timedelta(minutes=LOCK_MINUTES), 0
            audit.record(db, "sign_in_locked", user.id, detail={"how": "two_step"}, request=request)
        await db.commit()
        raise HTTPException(400, WRONG)
    row.failed_count, row.locked_until = 0, None
    return how


async def _pending(request: Request, db: AsyncSession) -> tuple[AuthSession, User] | None:
    """The session that still waits for a code, from this browser's cookie."""
    await optional_user(request, db)
    sid = getattr(request.state, "needs_code", None)
    sess = await db.get(AuthSession, sid) if sid else None
    user = await db.get(User, sess.user_id) if sess else None
    return (sess, user) if user is not None else None


class CodeIn(BaseModel):
    code: str = ""


@router.get("")
async def status(request: Request, db: AsyncSession = Depends(get_db)):
    user = await optional_user(request, db)
    if user is None:
        return {"pending": getattr(request.state, "needs_code", None) is not None, "on": False, "recovery_left": 0}
    row = await db.get(TwoStepLogin, user.id)
    on = bool(row and row.confirmed_at)
    return {"pending": False, "on": on, "recovery_left": len(row.recovery_hash or []) if on else 0}


@router.post("/verify")
async def verify(body: CodeIn, request: Request, db: AsyncSession = Depends(get_db)):
    """The second step of signing in."""
    found = await _pending(request, db)
    if found is None:
        raise HTTPException(401, "Sign in first.")
    sess, user = found
    how = await check(db, user, body.code, request)
    sess.needs_code = False
    from app.admin import audit

    audit.record(db, "two_step_passed", user.id, detail={"how": how}, request=request)
    await db.commit()
    return {"ok": True, "redirect": "/chat"}


@router.post("/cancel")
async def cancel(request: Request, db: AsyncSession = Depends(get_db)):
    """Leave the second step, to sign in as someone else."""
    found = await _pending(request, db)
    if found is not None:
        found[0].revoked = True
        await db.commit()
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@router.post("/start")
async def start(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """A new key to add to an authenticator app. Nothing changes until a code from it is confirmed."""
    import segno

    row = await _locked_row(db, user.id)
    if row is not None and row.confirmed_at is not None:
        raise HTTPException(409, "Two-step sign-in is already on.")
    if row is None:
        row = TwoStepLogin(user_id=user.id)
        db.add(row)
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    row.secret_enc, row.last_counter, row.failed_count, row.recovery_hash = encrypt(secret), 0, 0, []
    await db.commit()
    link = f"otpauth://totp/{quote('Lumio:' + user.email)}?secret={secret}&issuer=Lumio"
    qr = segno.make(link, error="m").svg_data_uri(scale=5, border=3, dark="#111111", light="#ffffff")
    return {"key": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), "link": link, "qr": qr}


@router.post("/confirm")
async def confirm(body: CodeIn, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Turn it on with a first code. Answers the recovery codes, shown only now, and signs out other devices."""
    from app.admin import audit
    from app.auth.email import _revoke_sessions

    row = await _locked_row(db, user.id)
    if row is None or not row.secret_enc:
        raise HTTPException(400, "Start again to get a new key.")
    if row.confirmed_at is not None:
        raise HTTPException(409, "Two-step sign-in is already on.")
    counter = matching_counter(decrypt(row.secret_enc) or "", _plain(body.code), 0)
    if counter is None:
        raise HTTPException(400, WRONG)
    codes = new_recovery_codes()
    row.confirmed_at, row.last_counter, row.recovery_hash = datetime.now(timezone.utc), counter, [_hash(c) for c in codes]
    audit.record(db, "two_step_on", user.id, request=request)
    await _revoke_sessions(db, user.id, keep=getattr(request.state, "auth_session_id", None))
    await db.commit()
    return {"ok": True, "recovery_codes": codes}


@router.post("/codes")
async def fresh_codes(body: CodeIn, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """New recovery codes; the old ones stop working."""
    from app.admin import audit

    await check(db, user, body.code, request)
    codes = new_recovery_codes()
    (await db.get(TwoStepLogin, user.id)).recovery_hash = [_hash(c) for c in codes]
    audit.record(db, "two_step_new_codes", user.id, request=request)
    await db.commit()
    return {"ok": True, "recovery_codes": codes}


@router.post("/off")
async def turn_off(body: CodeIn, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from app.admin import audit

    await check(db, user, body.code, request)
    await db.delete(await db.get(TwoStepLogin, user.id))
    audit.record(db, "two_step_off", user.id, request=request)
    await db.commit()
    return {"ok": True}


async def reset(db: AsyncSession, user_id: uuid.UUID) -> bool:
    """An admin lets someone who lost their phone and codes back in with their usual sign-in."""
    row = await _locked_row(db, user_id)
    if row is None:
        return False
    await db.delete(row)
    return True
