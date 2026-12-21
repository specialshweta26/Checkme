from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.automations import service
from app.automations import sources
from app.db import get_db
from app.deps import current_user
from app.jobs.worker import wake
from app.models import User

router = APIRouter(prefix="/automations", tags=["automations"])
webhook_router = APIRouter(prefix="/webhooks", tags=["webhooks"])


class WebhookAutomationIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    trigger: str = Field(min_length=1, max_length=160, description="Exact event type, such as issues or pull_request")
    action: str = Field(min_length=1, max_length=8000)
    condition: str = Field(default="", max_length=4000)
    agent_id: uuid.UUID | None = None
    requires_approval: bool = True


class AutomationPatch(BaseModel):
    enabled: bool | None = None
    requires_approval: bool | None = None
    name: str | None = None
    action: str | None = None
    condition: str | None = None
    trigger: str | None = None


class WatchIn(BaseModel):
    trigger_type: str
    source: sources.Source | None = None
    name: str
    trigger: str = ""  # page address, or how many waiting inbox cards is too many
    action: str
    condition: str = ""  # page: a phrase to look for (empty = any change)
    every_minutes: int = 60
    agent_id: uuid.UUID | None = None


@router.get("")
async def list_automations(
    agent_id: uuid.UUID | None = None,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    return {"automations": await service.list_automations(db, user, agent_id)}


@router.post("/webhooks")
async def create_webhook(
    body: WebhookAutomationIn,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await service.create_webhook(
            db,
            user,
            name=body.name,
            trigger=body.trigger,
            action=body.action,
            condition=body.condition,
            agent_id=body.agent_id,
            requires_approval=body.requires_approval,
        )
    except (ValueError, LookupError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/watches")
async def create_watch(body: WatchIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Create a page, inbox, or webhook-first source watch."""
    from app.agents.service import AgentError, get_agent
    from app.automations.triggers import create_trigger

    if body.trigger_type not in ("page", "inbox", "source"):
        raise HTTPException(400, "Unknown watch type.")
    agent = None
    if body.agent_id:
        try:
            agent = await get_agent(db, user, body.agent_id)
        except AgentError as exc:
            raise HTTPException(400, str(exc)) from exc
    try:
        if body.trigger_type == "source":
            return await sources.create(db,user,agent,body)
        return await create_trigger(db, user, trigger_type=body.trigger_type, name=body.name, trigger=body.trigger, action=body.action,
                                    condition=body.condition, agent=agent, every_minutes=body.every_minutes)  # fmt: skip
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/{automation_id}/check")
async def check_now(automation_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Check a watch now instead of waiting for its next turn."""
    from app.automations import watches
    from app.models import Automation

    row = await db.get(Automation, automation_id)
    if row is None or row.user_id != user.id or row.trigger_type not in watches.WATCH_TYPES:
        raise HTTPException(404, "No such watch.")
    if row.trigger_type == "source":
        await db.refresh(row,with_for_update=True)
        if not row.enabled:
            raise HTTPException(400,"Resume the watch first.")
        result = await sources.poll(db,row,manual=True)
        if result.get("job_id"):
            wake()
    elif row.trigger_type == "page":
        await watches.check_page(db, row)
    else:
        await watches.check_inbox(db, row)
    await db.refresh(row)
    return service.serialize_automation(row)


@router.patch("/{automation_id}")
async def patch_automation(
    automation_id: int,
    body: AutomationPatch,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    changes = body.model_dump(exclude_none=True)
    if list(changes) == ["enabled"]:
        try:
            return await service.set_enabled(db, user, automation_id, body.enabled)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
    if not changes:
        raise HTTPException(400, "Nothing to update")
    # The person's own edit in the app: the same rules as the agent's update_automation (watches always ask first).
    from app.agent.staff import update_automation
    from app.models import Automation

    out = await update_automation(db, user, {"automation_id": automation_id, **changes})
    if out.get("error"):
        raise HTTPException(404 if out["error"] == "automation not found" else 400, out["error"])
    row = await db.get(Automation, automation_id)
    return {**service.serialize_automation(row), **({"note": out["note"]} if out.get("note") else {})}


@router.delete("/{automation_id}")
async def delete_automation(
    automation_id: int,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        await service.delete(db, user, automation_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True}


@webhook_router.post("/microsoft-mail", include_in_schema=False)
async def microsoft_mail_notification(request: Request, db: AsyncSession = Depends(get_db)):
    """Graph's subscription check sends validationToken and expects it back as plain text within seconds."""
    from app.inbox import push
    from app.inbox.worker import wake_inbox

    token = request.query_params.get("validationToken")
    if token is not None:
        return PlainTextResponse(token[:1024])
    raw = await request.body()
    if len(raw) > push.MAX_BODY_BYTES:
        raise HTTPException(413, "Notification too large.")
    try:
        payload = json.loads(raw or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        payload = None
    users = await push.accept_notifications(db, payload)
    if users:
        wake_inbox(set(users))  # only the mailboxes that reported new mail
    return Response(status_code=202)  # the same for a bad secret, so a caller learns nothing


@webhook_router.post("/{automation_id}")
async def receive_webhook(
    automation_id: int,
    request: Request,
    secret: str = Header(default="", alias="X-Checkme-Secret"),
    user_event_id: str = Header(default="", alias="Idempotency-Key"),
    github_delivery: str = Header(default="", alias="X-GitHub-Delivery"),
    db: AsyncSession = Depends(get_db),
):
    raw = await request.body()
    if len(raw) > service.MAX_EVENT_BYTES:
        raise HTTPException(413, f"Webhook payload exceeds {service.MAX_EVENT_BYTES} bytes.")
    try:
        payload = json.loads(raw or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(400, "Webhook body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Webhook body must be a JSON object.")
    event_name = (
        request.headers.get("X-Event-Type")
        or request.headers.get("X-GitHub-Event")
        or str(payload.get("event") or "")
    ).strip()[:160]
    event_id = (user_event_id or github_delivery or str(payload.get("event_id") or "").strip())[:255]
    if not event_id:
        raise HTTPException(400, "Provide Idempotency-Key, X-GitHub-Delivery, or a JSON event_id.")
    try:
        result = await service.accept_webhook(
            db,
            automation_id,
            secret=secret,
            event_name=event_name,
            event_id=event_id,
            payload=payload,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(413, str(exc)) from exc
    if result.get("accepted") and not result.get("duplicate") and not result.get("ignored"):
        wake()
    return JSONResponse(result, status_code=200 if result.get("duplicate") or result.get("ignored") else 202)


@webhook_router.post("/watches/{source_id}")
async def source_delivery(source_id: int, request: Request, db: AsyncSession = Depends(get_db)):
    if request.headers.get("x-goog-resource-state") == "sync":
        return Response(status_code=204)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > service.MAX_EVENT_BYTES:
            raise HTTPException(413, "Event too large.")
        raw.extend(chunk)
    try:
        result = await sources.deliver(db, source_id, request.headers, bytes(raw))
    except PermissionError:
        raise HTTPException(403, "Invalid watch credentials.")
    except LookupError as exc:
        raise HTTPException(400 if isinstance(exc, KeyError) else 404, "Unknown watch or invalid record.")
    except (TypeError, ValueError, RecursionError):
        raise HTTPException(400, "Send a JSON record with a valid record key and Idempotency-Key.")
    if result.get("job_id") and not result.get("duplicate"):
        wake()
    return JSONResponse(result, status_code=202 if not result.get("duplicate") else 200)


@webhook_router.post("/google/gmail")
async def gmail_notification(request: Request, db: AsyncSession = Depends(get_db)):
    raw = await request.body()
    if len(raw) > service.MAX_EVENT_BYTES:
        raise HTTPException(413, "Notification too large.")
    try:
        await sources.gmail_push(
            db, json.loads(raw), request.headers.get("x-checkme-secret", ""), request.headers.get("authorization", "")
        )
    except PermissionError:
        raise HTTPException(403, "Unknown subscription.")
    except (ValueError, KeyError, TypeError, RecursionError):
        raise HTTPException(400, "Invalid notification.")
    return Response(status_code=204)


@router.post("/{automation_id}/watch-secret")
async def renew_secret(automation_id: int, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    import secrets
    from app.models import Automation

    row = await db.get(Automation, automation_id, with_for_update=True)
    if not row or row.user_id != user.id or row.trigger_type != "source":
        raise HTTPException(404, "Unknown watch.")
    secret = secrets.token_urlsafe(32)
    row.webhook_secret_hash = service._secret_hash(secret)
    await db.commit()
    return {**service.serialize_automation(row), "secret": secret}
