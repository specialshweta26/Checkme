"""Public webhooks for the registry channels (WhatsApp's stay in routes.py). Each one checks the platform's
signature or secret, answers fast, deduplicates retries and handles the message in the background."""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import service
from app.db import get_db

log = logging.getLogger(__name__)

router = APIRouter(prefix="/channels", tags=["channels"])
MAX_BODY = 1024 * 1024


async def _json_body(request: Request) -> tuple[bytes, dict]:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, "Payload too large")
    try:
        payload = json.loads(raw or b"{}")
    except ValueError as exc:
        raise HTTPException(400, "Invalid JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid payload")
    return raw, payload


async def _accept(db: AsyncSession, background: BackgroundTasks, messages, channel: str, before=None) -> int:
    accepted = 0
    for msg in messages:
        if await service.claim_message(db, msg.message_id, channel):
            accepted += 1
            if before is not None:
                background.add_task(before, msg)
            background.add_task(service.handle_inbound, msg)
    await db.commit()
    return accepted


@router.post("/telegram/webhook")
async def telegram_webhook(request: Request, background: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    from app.channels.telegram import CHANNEL as tg

    if not tg.enabled():
        raise HTTPException(404, "Telegram is not configured")
    if not tg.verify(request.headers.get("x-telegram-bot-api-secret-token")):
        log.warning("telegram webhook: bad or missing secret token")
        raise HTTPException(401, "Invalid secret")
    _, update = await _json_body(request)

    async def before(msg):
        if msg.kind == "button":
            await tg.answer_callback(str(msg.extra.get("callback_id") or ""))
        elif msg.kind in {"text", "audio", "image", "document"}:
            await tg.typing(msg.address)

    accepted = await _accept(db, background, tg.parse_inbound(update), "telegram", before)
    return {"ok": True, "accepted": accepted}
