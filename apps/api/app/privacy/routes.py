"""The privacy API (docs/PRIVACY.md): the public notice, a person's consent and requests, and the admin's side."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import audit
from app.admin.routes import admin_user
from app.auth import mailer
from app.auth.email import normalize_email
from app.config import get_settings
from app.db import get_db
from app.deps import current_user
from app.models import ConsentRecord, Incident, IncidentNotice, PrivacyNotice, PrivacyRequest, User
from app.privacy import incidents, processors, service, texts

router = APIRouter(prefix="/privacy", tags=["privacy"])
admin = APIRouter(prefix="/admin/privacy", tags=["admin"])


def _at(value) -> str | None:
    return value.isoformat() if value else None


# ------------------------------------------------------------------ for everyone


@router.get("/notice")
async def notice(db: AsyncSession = Depends(get_db)):
    """The published notice and terms. Public: people read it before they sign up."""
    row = await service.latest(db)
    if row is None:
        return {"published": False}
    return {"published": True, "version": row.version, "privacy": row.privacy_text, "terms": row.terms_text, "published_at": _at(row.published_at)}


@router.get("/me")
async def mine(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(PrivacyRequest).where(PrivacyRequest.user_id == user.id).order_by(PrivacyRequest.created_at.desc()).limit(50))).scalars()
    last = (await db.execute(select(ConsentRecord).where(ConsentRecord.user_id == user.id).order_by(ConsentRecord.at.desc()).limit(1))).scalar_one_or_none()
    published = await service.latest(db)
    return {
        "published": published is not None, "needed": await service.consent_needed(db, user), "withdrawn": user.consent_withdrawn_at is not None,
        "consent": {"action": last.action, "version": last.version, "at": _at(last.at)} if last else None,
        "kinds": service.KINDS,
        "requests": [{"id": str(r.id), "kind": r.kind, "message": r.message, "status": r.status, "answer": r.answer,
                      "created_at": _at(r.created_at), "due_at": _at(r.due_at)} for r in rows],
    }  # fmt: skip


class AcceptIn(BaseModel):
    version: int
    adult: bool = False


def _consent(user: User, action: str, version: int, request: Request, adult: bool = False) -> ConsentRecord:
    return ConsentRecord(user_id=user.id, action=action, version=version, adult=adult, ip=audit._ip(request),
                         user_agent=request.headers.get("user-agent", "")[:300])  # fmt: skip


@router.post("/accept")
async def accept(body: AcceptIn, request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    row = await service.latest(db)
    if row is None:
        raise HTTPException(400, "There is no notice to accept yet.")
    if body.version != row.version:
        raise HTTPException(409, "The notice has changed since you opened it. Read the new one first.")
    if not body.adult:
        raise HTTPException(400, "Lumio is for people aged 18 or over.")
    user.consent_version, user.consent_withdrawn_at = row.version, None
    db.add(_consent(user, "accepted", row.version, request, True))
    await db.commit()
    return {"ok": True}


@router.post("/withdraw")
async def withdraw(request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Stop all work on this person's data. Their data stays theirs to download or delete."""
    row = await service.latest(db)
    if row is None:
        raise HTTPException(400, "There is no notice yet, so there is no consent to withdraw. You can delete your account instead.")
    if user.consent_withdrawn_at is None:
        user.consent_withdrawn_at = datetime.now(timezone.utc)
        db.add(_consent(user, "withdrawn", row.version, request))
        await db.commit()
    return {"ok": True}


class RequestIn(BaseModel):
    kind: str
    message: str = Field(min_length=1, max_length=4000)


@router.post("/requests")
async def ask(body: RequestIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    if body.kind not in service.KINDS:
        raise HTTPException(400, "Choose what this is about.")
    if not body.message.strip():
        raise HTTPException(400, "Say what you need.")
    day = datetime.now(timezone.utc) - timedelta(days=1)
    if (await db.execute(select(func.count()).select_from(PrivacyRequest).where(PrivacyRequest.user_id == user.id, PrivacyRequest.created_at > day))).scalar_one() >= 10:
        raise HTTPException(429, "That's a lot of requests in one day. Try again tomorrow.")
    cfg = await service.settings(db)
    row = PrivacyRequest(user_id=user.id, kind=body.kind, message=body.message.strip(), due_at=datetime.now(timezone.utc) + timedelta(days=int(cfg["answer_days"])))
    db.add(row)
    await db.commit()
    to = [cfg["contact_email"]] if cfg["contact_email"] else await service.admin_emails(db)
    title = f"Privacy request: {service.KINDS[row.kind]}"
    text, page = mailer.render(title, [f"From {user.email}. Answer it by {row.due_at:%d %B %Y}."], "Open the request", f"{get_settings().public_web_url}/admin/privacy")
    for address in to:
        await mailer.send(address, title, text, page)
    return {"ok": True, "id": str(row.id), "due_at": _at(row.due_at)}


# ------------------------------------------------------------------ for admins


def _incident(row: Incident, n: dict) -> dict:
    fields = ("title", "what", "happened", "cause", "data_kinds", "consequences", "measures", "prevention", "advice", "everyone", "emails")
    return {"id": str(row.id), **{f: getattr(row, f) for f in fields}, **n, "found_at": _at(row.found_at), "report_due": _at(incidents.due(row)),
            "board_told_at": _at(row.board_told_at), "board_reported_at": _at(row.board_reported_at), "telling_at": _at(row.telling_at),
            "people_told_at": _at(row.people_told_at), "closed_at": _at(row.closed_at)}  # fmt: skip


@admin.get("")
async def overview(me: User = Depends(admin_user), db: AsyncSession = Depends(get_db)):
    from app.auth import two_step

    cfg = await service.settings(db)
    row = await service.latest(db)
    asks = (await db.execute(select(PrivacyRequest, User.email).join(User, User.id == PrivacyRequest.user_id)
                             .order_by(PrivacyRequest.status.desc(), PrivacyRequest.due_at).limit(200))).all()  # fmt: skip
    people = (await db.execute(select(func.count(User.id)))).scalar_one()
    required = await service.required_version(db)
    accepted = (await db.execute(select(func.count(User.id)).where(User.consent_version >= max(1, required), User.consent_withdrawn_at.is_(None)))).scalar_one()
    withdrawn = (await db.execute(select(func.count(User.id)).where(User.consent_withdrawn_at.is_not(None)))).scalar_one()
    inc = (await db.execute(select(Incident).order_by(Incident.created_at.desc()).limit(50))).scalars().all()
    used = processors.in_use()
    return {
        "settings": {k: v for k, v in cfg.items() if not k.startswith("draft_")},
        "draft": {"privacy": cfg["draft_privacy"] or texts.privacy(cfg, used), "terms": cfg["draft_terms"] or texts.terms(cfg),
                  "edited": bool(cfg["draft_privacy"] or cfg["draft_terms"])},
        "published": {"version": row.version, "at": _at(row.published_at)} if row else None,
        "consent": {"people": people, "accepted": accepted if row else 0, "withdrawn": withdrawn},
        "processors": used, "my_two_step": await two_step.is_on(db, me.id), "mail": mailer.configured(),
        "requests": [{"id": str(r.id), "email": e, "kind": service.KINDS.get(r.kind, r.kind), "message": r.message, "status": r.status, "answer": r.answer,
                      "created_at": _at(r.created_at), "due_at": _at(r.due_at)} for r, e in asks],
        "incidents": [_incident(i, await incidents.counts(db, i)) for i in inc],
    }  # fmt: skip


class SettingsIn(BaseModel):
    company: str | None = Field(None, max_length=200)
    address: str | None = Field(None, max_length=500)
    contact_name: str | None = Field(None, max_length=200)
    contact_email: str | None = Field(None, max_length=320)
    contact_phone: str | None = Field(None, max_length=40)
    regions: str | None = Field(None, max_length=500)
    log_days: int | None = Field(None, ge=service.LOG_DAYS_MIN, le=3650)
    answer_days: int | None = Field(None, ge=1, le=90)
    admins_need_two_step: bool | None = None
    draft_privacy: str | None = Field(None, max_length=60000)
    draft_terms: str | None = Field(None, max_length=60000)


@admin.post("/settings")
async def change_settings(body: SettingsIn, request: Request, me: User = Depends(admin_user), db: AsyncSession = Depends(get_db)):
    from app.auth import two_step

    change = {k: v.strip() if isinstance(v, str) else v for k, v in body.model_dump(exclude_none=True).items()}
    if change.get("contact_email"):
        change["contact_email"] = normalize_email(change["contact_email"])
    if change.get("admins_need_two_step") and not await two_step.is_on(db, me.id):
        raise HTTPException(400, "Turn on two-step sign-in for your own account first, under Your data.")
    await service.save_settings(db, change)
    audit.record(db, "privacy_settings", me.id, detail={"changed": sorted(change)}, request=request)
    await db.commit()
    return {"ok": True}


class PublishIn(BaseModel):
    ask_again: bool = True


@admin.post("/publish")
async def publish(body: PublishIn, request: Request, me: User = Depends(admin_user), db: AsyncSession = Depends(get_db)):
    """Make the draft the notice people see. The first one, and any that asks again, has to be accepted by everyone."""
    cfg = await service.settings(db)
    missing = [label for key, label in (("company", "company name"), ("address", "address"), ("contact_name", "contact person"), ("contact_email", "contact email")) if not cfg[key]]
    if missing:
        raise HTTPException(400, f"Fill in and save the {', '.join(missing)} first.")
    privacy = cfg["draft_privacy"] or texts.privacy(cfg, processors.in_use())
    terms = cfg["draft_terms"] or texts.terms(cfg)
    for name, value in (("privacy notice", privacy), ("terms", terms)):
        if texts.TODO in value:
            raise HTTPException(400, f"The {name} still has a part marked {texts.TODO}…]. Fill it in and save the draft first.")
    # One publish at a time: the row lock on the settings makes the next version number safe.
    await service.save_settings(db, {})
    last = await service.latest(db)
    row = PrivacyNotice(version=(last.version if last else 0) + 1, privacy_text=privacy, terms_text=terms, ask_again=body.ask_again or last is None, published_by=me.id)
    db.add(row)
    audit.record(db, "privacy_notice_published", me.id, detail={"version": row.version, "ask_again": row.ask_again}, request=request)
    await db.commit()
    service.forget_cache()
    return {"ok": True, "version": row.version}


class AnswerIn(BaseModel):
    answer: str = Field(min_length=1, max_length=4000)


@admin.post("/requests/{request_id}/answer")
async def answer(request_id: uuid.UUID, body: AnswerIn, request: Request, me: User = Depends(admin_user), db: AsyncSession = Depends(get_db)):
    row = await db.get(PrivacyRequest, request_id)
    if row is None:
        raise HTTPException(404, "No such request.")
    if not body.answer.strip():
        raise HTTPException(400, "Write an answer first.")
    row.answer, row.status, row.answered_at = body.answer.strip(), "answered", datetime.now(timezone.utc)
    person = await db.get(User, row.user_id)
    audit.record(db, "privacy_request_answered", row.user_id, me.id, detail={"kind": row.kind}, request=request)
    await db.commit()
    text, page = mailer.render("We answered your privacy request", [row.answer], "Open your requests", f"{get_settings().public_web_url}/account")
    return {"ok": True, "emailed": await mailer.send(person.email, "We answered your privacy request", text, page)}


class IncidentIn(BaseModel):
    title: str | None = Field(None, max_length=200)
    found_at: datetime | None = None
    happened: str | None = Field(None, max_length=300)
    what: str | None = Field(None, max_length=4000)
    cause: str | None = Field(None, max_length=4000)
    data_kinds: str | None = Field(None, max_length=1000)
    consequences: str | None = Field(None, max_length=4000)
    measures: str | None = Field(None, max_length=4000)
    prevention: str | None = Field(None, max_length=4000)
    advice: str | None = Field(None, max_length=4000)
    everyone: bool | None = None
    emails: list[str] | None = Field(None, max_length=20000)


def _fill(row: Incident, body: IncidentIn) -> None:
    change = body.model_dump(exclude_none=True)
    if "found_at" in change:
        found = change["found_at"]
        change["found_at"] = found if found.tzinfo else found.replace(tzinfo=timezone.utc)
        if change["found_at"] > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise HTTPException(400, "The time it was found is in the future.")
    if "emails" in change:
        change["emails"] = sorted({normalize_email(e) for e in change["emails"] if e.strip()})
    for k, v in change.items():
        setattr(row, k, v.strip() if isinstance(v, str) else v)


async def _get(db: AsyncSession, incident_id: uuid.UUID, lock: bool = False) -> Incident:
    row = await db.get(Incident, incident_id, with_for_update=lock)
    if row is None:
        raise HTTPException(404, "No such entry.")
    return row


@admin.post("/incidents")
async def open_incident(body: IncidentIn, request: Request, me: User = Depends(admin_user), db: AsyncSession = Depends(get_db)):
    if not (body.title or "").strip():
        raise HTTPException(400, "Give it a short title.")
    row = Incident(found_at=datetime.now(timezone.utc), created_by=me.id, emails=[], reminded=[])
    _fill(row, body)
    db.add(row)
    await db.flush()
    audit.record(db, "incident_opened", me.id, target=row.title, detail={"id": str(row.id)}, request=request)
    await db.commit()
    return _incident(row, await incidents.counts(db, row))


@admin.post("/incidents/{incident_id}")
async def change_incident(incident_id: uuid.UUID, body: IncidentIn, me: User = Depends(admin_user), db: AsyncSession = Depends(get_db)):
    row = await _get(db, incident_id, lock=True)
    if row.telling_at is not None and (body.everyone is not None or body.emails is not None):
        raise HTTPException(409, "People have been told already, so who is affected can't change. Open a new entry for others.")
    _fill(row, body)
    await db.commit()
    return _incident(row, await incidents.counts(db, row))


class MarkIn(BaseModel):
    step: str


@admin.post("/incidents/{incident_id}/mark")
async def mark(incident_id: uuid.UUID, body: MarkIn, request: Request, me: User = Depends(admin_user), db: AsyncSession = Depends(get_db)):
    """Record that the company told the Board, filed the full report, or closed the entry."""
    column = {"board_told": "board_told_at", "board_reported": "board_reported_at", "closed": "closed_at"}.get(body.step)
    if column is None:
        raise HTTPException(400, "Unknown step.")
    row = await _get(db, incident_id, lock=True)
    if getattr(row, column) is None:
        setattr(row, column, datetime.now(timezone.utc))
        audit.record(db, f"incident_{body.step}", me.id, target=row.title, detail={"id": str(row.id)}, request=request)
        await db.commit()
    return _incident(row, await incidents.counts(db, row))


@admin.post("/incidents/{incident_id}/tell")
async def tell(incident_id: uuid.UUID, request: Request, me: User = Depends(admin_user), db: AsyncSession = Depends(get_db)):
    """Email the people affected. The console asks the admin to confirm first."""
    from app.db import SessionLocal

    if not mailer.configured():
        raise HTTPException(400, "This server can't send email yet, so nobody can be told this way.")
    row = await _get(db, incident_id, lock=True)
    needs = [label for key, label in (("what", "what happened"), ("data_kinds", "the data involved"), ("consequences", "what it can mean"),
                                      ("measures", "what you are doing"), ("advice", "what people can do")) if not getattr(row, key)]  # fmt: skip
    if needs:
        raise HTTPException(400, f"Fill in and save {', '.join(needs)} first. People are told all of it.")
    n = await incidents.counts(db, row)
    if not n["affected"]:
        raise HTTPException(400, "Nobody is marked as affected yet.")
    if row.telling_at is None:
        row.telling_at = datetime.now(timezone.utc)
        audit.record(db, "incident_people_told", me.id, target=row.title, detail={"id": str(row.id), "people": n["affected"]}, request=request)
    elif row.people_told_at is not None and n["failed"]:  # try the ones that failed again
        await db.execute(delete(IncidentNotice).where(IncidentNotice.incident_id == row.id, IncidentNotice.ok.is_(False)))
        row.people_told_at = None
    await db.commit()
    incidents.start_telling(SessionLocal, row.id)
    return {"ok": True, **n}


@admin.get("/incidents/{incident_id}/report", response_class=PlainTextResponse)
async def draft_report(incident_id: uuid.UUID, _: User = Depends(admin_user), db: AsyncSession = Depends(get_db)):
    row = await _get(db, incident_id)
    return PlainTextResponse(incidents.report(row, await service.settings(db), await incidents.counts(db, row)),
                             headers={"Content-Disposition": 'attachment; filename="breach-report-draft.txt"'})  # fmt: skip
