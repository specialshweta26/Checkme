from __future__ import annotations

import uuid

import asyncio
import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal, get_db, engine
from app.config import get_settings
from app.deps import current_user
from app.inbox import service
from app.models import User

log = logging.getLogger(__name__)
router = APIRouter(prefix="/inbox", tags=["inbox"])


class DraftIn(BaseModel):
    draft: str = ""
    attachment_keys: list[str] = []
    cc: list[str] | str = ""
    bcc: list[str] | str = ""
    reply_all: bool = False


class RephraseIn(BaseModel):
    tone: str = "professional"
    instruction: str = ""
    draft: str = ""


class BatchIn(BaseModel):
    action: str
    confirm: bool = False
    item_ids: list[str] = []


@router.get("/badge")
async def inbox_badge(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await service.badge(db, user)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, str(exc)[:300]) from exc


@router.post("/seen")
async def mark_inbox_seen(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await service.mark_alerts_seen(db, user)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, str(exc)[:300]) from exc


_slots = asyncio.Semaphore(max(1, min(4, get_settings().db_pool_size // 4)))
_polls = {}


async def _poll(user_id):
    async with _slots:
        if engine.pool.checkedout() >= max(1, engine.pool.size() - 1):
            return False
        async with SessionLocal() as db:
            current = await db.get(User, user_id)
            if current is None or current.suspended_at:
                return None
            return await service.badge(db, current)


async def _shared_badge(user_id):
    task = _polls.get(user_id)
    if task is None:
        task = asyncio.create_task(_poll(user_id))
        _polls[user_id] = task

        def done(finished):
            _polls.pop(user_id, None)
            if not finished.cancelled():
                finished.exception()

        task.add_done_callback(done)
    return await asyncio.shield(task)


@router.get("/events")
async def inbox_events(user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    user_id = user.id
    # This stream stays open as long as the page does. Give the request's connection back now (the loop below opens
    # a short session each tick); otherwise every open tab holds a pooled connection in an idle transaction, which
    # exhausts the pool with enough users online and blocks startup migrations on deploy.
    await db.close()

    async def gen():
        last = None
        delay = 2
        while True:
            try:
                badge = await _shared_badge(user_id)
                if badge is None:
                    break
                if badge is False:
                    delay = min(30, delay * 2)
                    yield ": busy\n\n"
                    await asyncio.sleep(delay)
                    continue
                delay = 2
                payload = {
                    "count": badge.get("count") or 0,
                    "pending": badge.get("pending") or 0,
                    "items": badge.get("items") or [],
                    "inbox": badge.get("inbox") or [],
                    "connected": badge.get("connected", True),
                }
                stamp = (
                    payload["count"],
                    tuple(row.get("id") for row in payload["items"][:20]),
                    tuple((row.get("id"), row.get("classification"), row.get("draft")) for row in payload["inbox"][:40]),
                )
                if stamp != last:
                    yield f"event: inbox\ndata: {json.dumps(payload)}\n\n"
                    last = stamp
                else:
                    yield ": ping\n\n"
            except asyncio.CancelledError:
                break
            except Exception:  # noqa: BLE001
                log.exception("inbox stream failed")
                delay = min(30, delay * 2)
                yield ": retrying\n\n"
            await asyncio.sleep(delay)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("")
async def list_inbox(live: bool = False, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await service.list_inbox(db, user, live=live, mark_seen=False)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, str(exc)[:300]) from exc


@router.post("/batch")
async def inbox_batch(body: BatchIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await service.batch_mailbox(db, user, body.action, confirm=body.confirm, item_ids=body.item_ids)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, str(exc)[:300]) from exc


@router.patch("/{item_id}")
async def patch_draft(
    item_id: uuid.UUID,
    body: DraftIn,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await service.save_draft(db, user, item_id, body.draft)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/{item_id}/thread")
async def inbox_thread(
    item_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await service.open_full_thread(db, user, item_id=item_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, str(exc)[:300]) from exc


@router.post("/{item_id}/rephrase")
async def rephrase_draft(
    item_id: uuid.UUID,
    body: RephraseIn,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    if body.draft.strip():
        try:
            await service.save_draft(db, user, item_id, body.draft)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
    try:
        return await service.rephrase(db, user, item_id, tone=body.tone, instruction=body.instruction)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, str(exc)[:300]) from exc


@router.get("/alerts")
async def inbox_alerts(every: bool = False, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Mail that needs a reply, for the Daily Digest: from a key contact, urgent or about a promise first. ``every`` adds
    the rest of the past week's mail waiting for a reply."""
    from app.inbox.alerts import LABELS, open_alerts, other_replies

    names, slugs = service._connector_labels(await service.mail_connectors(db, user))
    items = await open_alerts(db, user.id)
    if every:
        items += await other_replies(db, user.id, {i.id for i in items})
    return {"alerts": [{**service.serialize(i, names.get(i.connector_id, ""), slugs.get(i.connector_id, "")),
                        "alert_label": LABELS.get(i.alert_reason, "")} for i in items]}


class AlertIn(BaseModel):
    state: str  # dismissed


@router.post("/{item_id}/alert")
async def update_alert(item_id: uuid.UUID, body: AlertIn, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """'Not now' on a card: it leaves the Daily Digest (the email stays in the inbox)."""
    if body.state != "dismissed":
        raise HTTPException(400, "Only dismissing a card is supported.")
    try:
        item = await service.get_item(db, user, item_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    item.alert_state = "dismissed"
    await db.commit()
    return {"ok": True}


@router.post("/{item_id}/redraft")
async def redraft_mail(item_id: uuid.UUID, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await service.redraft(db, user, item_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, str(exc)[:300]) from exc


@router.post("/{item_id}/send")
async def send_draft(
    item_id: uuid.UUID,
    body: DraftIn,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await service.send_reply(
            db,
            user,
            item_id,
            body.draft or None,
            body.attachment_keys,
            cc=body.cc,
            bcc=body.bcc,
            reply_all=body.reply_all,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, str(exc)[:300]) from exc


@router.post("/{item_id}/delete")
async def delete_mail(
    item_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await service.delete_item(db, user, item_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, str(exc)[:300]) from exc


@router.post("/{item_id}/preview-classification")
async def preview_classification(item_id: uuid.UUID, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    """Replay triage on a transient card. Never send, rewrite the original or change its status."""
    from app.agent.meter import metered, over_budget
    from app.cache import rate_limited
    from app.inbox.memory_context import contexts_for
    from app.models import InboxItem

    if await rate_limited(f"preview:{user.id}", 5, 60) or await over_budget(db, user.id):
        raise HTTPException(429, "Inbox preview limit reached.")
    try:
        item = await service.get_item(db, user, item_id)
        runtime = await service.connector_for(db, user, item.connector_id)
        if runtime is None:
            raise LookupError
        ctx = (await contexts_for(db, user, [item])).get(item.id)
        copy = InboxItem(**{col.name: getattr(item, col.name) for col in InboxItem.__table__.columns})
        copy.classification = ""
        with metered(user.id, "inbox"):
            await service._classify_one(copy, runtime, ctx)
        return {"classification": copy.classification or "unknown"}
    except LookupError:
        raise HTTPException(404, "Inbox item or connector unavailable.") from None
