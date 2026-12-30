"""The privacy notice, consent, requests, and the log kept after an account is deleted (docs/PRIVACY.md).

Until an admin publishes a notice, none of this asks anyone anything. From then on everyone accepts the notice, says
they are an adult, and can withdraw as easily. Withdrawing stops all work on their data, in the background too
(``User.stopped``), and leaves them their data, their requests and the delete button.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import AuditEvent, ConsentRecord, PrivacyNotice, PrivacyRequest, PrivacySettings, RetainedEvent, User

log = logging.getLogger(__name__)

LOG_DAYS_MIN = 365  # DPDP Rules 2025, rule 8(3)
DEFAULTS = {"company": "", "address": "", "contact_name": "", "contact_email": "", "contact_phone": "", "regions": "",
            "log_days": 400, "answer_days": 30, "admins_need_two_step": False, "draft_privacy": "", "draft_terms": ""}  # fmt: skip
KINDS = {"access": "See my data", "correct": "Correct my data", "erase": "Erase some data", "nominate": "Name someone to act for me",
         "complaint": "Complaint", "other": "Something else"}  # fmt: skip
CACHE_S = 30
CONSENT_MESSAGE = "Read and accept the privacy notice to go on."
_required: tuple[float, int] | None = None


def forget_cache() -> None:
    global _required
    _required = None


async def settings(db: AsyncSession) -> dict:
    row = await db.get(PrivacySettings, 1)
    return {**DEFAULTS, **((row.data if row else None) or {})}


async def save_settings(db: AsyncSession, change: dict) -> dict:
    row = await db.get(PrivacySettings, 1, with_for_update=True)
    if row is None:
        row = PrivacySettings(id=1, data={})
        db.add(row)
    row.data = {**(row.data or {}), **{k: v for k, v in change.items() if k in DEFAULTS}}
    row.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return {**DEFAULTS, **row.data}


async def latest(db: AsyncSession) -> PrivacyNotice | None:
    return (await db.execute(select(PrivacyNotice).order_by(PrivacyNotice.version.desc()).limit(1))).scalar_one_or_none()


async def required_version(db: AsyncSession) -> int:
    """The notice everyone has to have accepted: the newest that asks again. 0 before the first. Cached half a minute."""
    global _required
    if _required and time.monotonic() - _required[0] < CACHE_S:
        return _required[1]
    n = (await db.execute(select(func.max(PrivacyNotice.version)).where(PrivacyNotice.ask_again.is_(True)))).scalar() or 0
    _required = (time.monotonic(), int(n))
    return int(n)


async def consent_needed(db: AsyncSession, user: User) -> bool:
    if user.consent_withdrawn_at is not None:
        return True
    return (user.consent_version or 0) < await required_version(db)


OPEN_PATHS = ("/api/me", "/api/auth/", "/api/privacy", "/api/admin")


async def gate(db: AsyncSession, user: User, path: str) -> bool:
    """Whether this request may go on. A person's own data, sign-in and privacy pages always may."""
    if path == "/api/me" or path.startswith(tuple(p if p.endswith("/") else p + "/" for p in OPEN_PATHS)):
        return True
    return not await consent_needed(db, user)


def person_key(email: str) -> str:
    """The person as a code: whoever has the address can find their entries, the log alone doesn't name anyone."""
    return hmac.new(get_settings().session_secret.encode(), f"retained:{(email or '').strip().lower()}".encode(), hashlib.sha256).hexdigest()


async def retain(db: AsyncSession, user: User) -> int:
    """Before an account is deleted: copy its security log and consents to the log the law wants kept. Same transaction."""
    who = person_key(user.email)
    n = 0
    for e in (await db.execute(select(AuditEvent).where(AuditEvent.user_id == user.id))).scalars():
        db.add(RetainedEvent(person_key=who, at=e.at, action=e.action, ip=e.ip))
        n += 1
    for c in (await db.execute(select(ConsentRecord).where(ConsentRecord.user_id == user.id))).scalars():
        db.add(RetainedEvent(person_key=who, at=c.at, action=f"consent_{c.action}_v{c.version}", ip=c.ip))
        n += 1
    for r in (await db.execute(select(PrivacyRequest).where(PrivacyRequest.user_id == user.id))).scalars():
        db.add(RetainedEvent(person_key=who, at=r.created_at, action=f"request_{r.kind}_{r.status}"))
        n += 1
    db.add(RetainedEvent(person_key=who, at=datetime.now(timezone.utc), action="account_deleted"))
    await db.flush()
    return n + 1


async def tidy(session_factory, now: datetime | None = None) -> int:
    """Delete log entries older than the time set in the console (a year at least). Who was made an admin stays:
    setup relies on it (app/auth/access.py)."""
    from sqlalchemy import delete

    async with session_factory() as db:
        days = max(LOG_DAYS_MIN, int((await settings(db))["log_days"] or 0))
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
        a = await db.execute(delete(AuditEvent).where(AuditEvent.at < cutoff, AuditEvent.action.not_in(("admin_claimed", "admin_added", "admin_removed"))))
        b = await db.execute(delete(RetainedEvent).where(RetainedEvent.at < cutoff))
        await db.commit()
    return (a.rowcount or 0) + (b.rowcount or 0)


async def admin_emails(db: AsyncSession) -> list[str]:
    from app.auth import access

    rows = (await db.execute(select(User).where(User.admin_since.is_not(None), User.suspended_at.is_(None)))).scalars()
    return sorted(access.env_admins() | {u.email.strip().lower() for u in rows if u.email})
