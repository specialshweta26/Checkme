"""The breach register (docs/PRIVACY.md "Breaches"): what happened, the 72-hour clock, telling the people affected.

DPDP Rules 2025, rule 7: the people affected and the Data Protection Board are told without delay, and the Board gets
a full report within 72 hours of the company knowing. Lumio keeps the clock, writes to the people and drafts the
report; filing it with the Board is the company's own act.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import mailer
from app.config import get_settings
from app.models import AuditEvent, Incident, IncidentNotice, PrivacyRequest, User
from app.privacy import service

log = logging.getLogger(__name__)
REPORT_HOURS = 72
WARN_HOURS = 24
BATCH = 50
AT_ONCE = 5
EVERY_S = 900
LOCKS_AN_HOUR = 5  # accounts locked for wrong passwords or codes in an hour: someone may be guessing
_running: set = set()


def due(row: Incident) -> datetime:
    return row.found_at + timedelta(hours=REPORT_HOURS)


def _affected(row: Incident):
    q = select(User).where(User.created_at <= row.created_at)
    return q if row.everyone else q.where(func.lower(User.email).in_(row.emails or [""]))


async def counts(db: AsyncSession, row: Incident) -> dict:
    people = (await db.execute(select(func.count()).select_from(_affected(row).subquery()))).scalar_one()
    q = select(func.count()).select_from(IncidentNotice).where(IncidentNotice.incident_id == row.id)
    sent = (await db.execute(q.where(IncidentNotice.ok.is_(True)))).scalar_one()
    failed = (await db.execute(q.where(IncidentNotice.ok.is_(False)))).scalar_one()
    return {"affected": people, "told": sent, "failed": failed}


def _message(row: Incident, cfg: dict) -> tuple[str, list[str]]:
    contact = ", ".join(x for x in (cfg["contact_name"], cfg["contact_email"], cfg["contact_phone"]) if x)
    return "About your data in Lumio", [
        "We found a security problem that involves your personal data. This is what we know.",
        f"What happened: {row.what}",
        f"When: found on {row.found_at:%d %B %Y at %H:%M} UTC." + (f" It happened {row.happened}." if row.happened else ""),
        f"Data involved: {row.data_kinds}",
        f"What it can mean for you: {row.consequences}",
        f"What we are doing: {row.measures}",
        f"What you can do: {row.advice}",
        *([f"Questions: {contact}"] if contact else []),
    ]


async def tell_people(session_factory, incident_id) -> None:
    """Email everyone affected who hasn't been told yet, in small batches, one process at a time. Each batch is saved
    when it ends, so a restart goes on where it stopped (``check`` picks it up)."""
    while True:
        async with session_factory() as db:
            row = await db.get(Incident, incident_id)
            if row is None:
                return
            if not (await db.execute(select(func.pg_try_advisory_xact_lock(row.id.int % (1 << 62))))).scalar_one():
                return  # another process is on it
            cfg = await service.settings(db)
            told = exists().where(IncidentNotice.incident_id == row.id, IncidentNotice.user_id == User.id)
            people = list((await db.execute(_affected(row).where(~told).order_by(User.id).limit(BATCH))).scalars())
            if not people:
                row.people_told_at = row.people_told_at or datetime.now(timezone.utc)
                await db.commit()
                return
            subject, lines = _message(row, cfg)
            text, page = mailer.render(subject, lines)
            slots = asyncio.Semaphore(AT_ONCE)

            async def one(user):
                async with slots:
                    return user.id, await mailer.send(user.email, subject, text, page)

            for user_id, ok in await asyncio.gather(*(one(u) for u in people)):
                db.add(IncidentNotice(incident_id=row.id, user_id=user_id, ok=bool(ok)))
            await db.commit()


def start_telling(session_factory, incident_id) -> None:
    task = asyncio.create_task(tell_people(session_factory, incident_id))
    _running.add(task)
    task.add_done_callback(_running.discard)


def report(row: Incident, cfg: dict, n: dict) -> str:
    """A draft of the report to the Board, from what the register holds."""
    def line(label, value):
        return f"{label}: {value or '(not filled in)'}"

    return "\n".join([
        "PERSONAL DATA BREACH REPORT (draft, check before filing)", "",
        line("Company", cfg["company"]), line("Address", cfg["address"]),
        line("Contact", ", ".join(x for x in (cfg["contact_name"], cfg["contact_email"], cfg["contact_phone"]) if x)), "",
        line("Breach", row.title), line("Found", f"{row.found_at:%Y-%m-%d %H:%M} UTC"), line("Report due", f"{due(row):%Y-%m-%d %H:%M} UTC"),
        line("When it happened", row.happened), "",
        line("What happened", row.what), line("Cause and who caused it, if known", row.cause), line("Personal data involved", row.data_kinds),
        line("People affected", n["affected"]), line("Likely consequences", row.consequences), "",
        line("Measures taken and planned", row.measures), line("Steps to prevent it happening again", row.prevention), "",
        line("Told the Board first", f"{row.board_told_at:%Y-%m-%d %H:%M} UTC" if row.board_told_at else ""),
        line("People told", f"{n['told']} by email, {n['failed']} could not be reached by email"), line("Advice given to them", row.advice), "",
    ])  # fmt: skip


async def _mail_admins(db: AsyncSession, title: str, lines: list[str], path: str = "/admin/privacy") -> None:
    text, page = mailer.render(title, lines, "Open the admin console", f"{get_settings().public_web_url}{path}")
    for to in await service.admin_emails(db):
        await mailer.send(to, title, text, page)


async def check(session_factory, now: datetime | None = None) -> list[str]:
    """Reminders to the admins: a breach report or a privacy request coming due, and many locked accounts. Each once."""
    now = now or datetime.now(timezone.utc)
    sent: list[str] = []
    async with session_factory() as db:
        for incident_id in (await db.execute(select(Incident.id).where(Incident.telling_at.is_not(None), Incident.people_told_at.is_(None)))).scalars():
            start_telling(session_factory, incident_id)  # the process that was writing to people stopped
        open_ones = select(Incident).where(Incident.board_reported_at.is_(None), Incident.closed_at.is_(None)).with_for_update(skip_locked=True)
        for row in (await db.execute(open_ones)).scalars().all():
            stage = "overdue" if now > due(row) else "soon" if now > due(row) - timedelta(hours=WARN_HOURS) else ""
            if stage and stage not in (row.reminded or []):
                row.reminded = [*(row.reminded or []), stage]
                await db.commit()
                word = "is overdue" if stage == "overdue" else f"is due at {due(row):%H:%M} UTC on {due(row):%d %B}"
                await _mail_admins(db, f"The breach report {word}", [f"{row.title}: the full report to the Data Protection Board {word}."])
                sent.append(f"incident_{stage}")
        late = select(PrivacyRequest).where(PrivacyRequest.status == "open", PrivacyRequest.reminded.is_(False),
                                            PrivacyRequest.due_at < now + timedelta(days=7)).limit(100).with_for_update(skip_locked=True)  # fmt: skip
        rows = (await db.execute(late)).scalars().all()
        if rows:
            for r in rows:
                r.reminded = True
            await db.commit()
            await _mail_admins(db, "Privacy requests are waiting", [f"{len(rows)} requests need an answer within 7 days."])
            sent.append("requests")
        locked = (await db.execute(select(func.count(func.distinct(AuditEvent.user_id))).where(
            AuditEvent.action == "sign_in_locked", AuditEvent.at > now - timedelta(hours=1)))).scalar_one()  # fmt: skip
        if locked >= LOCKS_AN_HOUR and await _once("privacy:locks", 3600):
            await _mail_admins(db, "Many accounts were locked",
                               [f"{locked} accounts were locked in the last hour after wrong passwords or codes. Someone may be guessing."], "/admin")  # fmt: skip
            sent.append("locks")
    return sent


async def _once(key: str, seconds: int) -> bool:
    try:
        from app.cache import get_redis

        return bool(await get_redis().set(key, b"1", ex=seconds, nx=True))
    except Exception:  # noqa: BLE001 - without Redis nobody could tell what was already sent
        log.info("security alert not sent: no Redis")
        return False


async def loop() -> None:
    from app.db import SessionLocal

    await asyncio.sleep(120)
    while True:
        try:
            await check(SessionLocal)
        except Exception:  # noqa: BLE001
            log.exception("privacy reminders failed")
        await asyncio.sleep(EVERY_S)
