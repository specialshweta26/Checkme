"""Public webhooks for the registry channels (WhatsApp's stay in routes.py). Each one checks the platform's
signature or secret, answers fast, deduplicates retries and handles the message in the background."""

from __future__ import annotations

import json
import logging

from urllib.parse import parse_qsl

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import service
from app.db import get_db
from app.deps import current_user
from app.models import User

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


# ---------------------------------------------------------------- Slack


def _slack():
    from app.channels.slack import CHANNEL as sl

    if not sl.enabled():
        raise HTTPException(404, "Slack is not configured")
    return sl


async def _slack_raw(request: Request, sl) -> bytes:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, "Payload too large")
    if not sl.verify(raw, request.headers.get("x-slack-request-timestamp"), request.headers.get("x-slack-signature")):
        log.warning("slack webhook: bad, missing or stale signature")
        raise HTTPException(401, "Invalid signature")
    return raw


@router.post("/slack/events")
async def slack_events(request: Request, background: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    sl = _slack()
    raw = await _slack_raw(request, sl)
    try:
        envelope = json.loads(raw or b"{}")
    except ValueError as exc:
        raise HTTPException(400, "Invalid JSON") from exc
    if envelope.get("type") == "url_verification":
        return {"challenge": str(envelope.get("challenge") or "")}
    if envelope.get("type") == "event_callback" and (envelope.get("event") or {}).get("type") in {"app_uninstalled", "tokens_revoked"}:
        await _slack_uninstalled(db, str(envelope.get("team_id") or ""))
        return {"ok": True}
    accepted = await _accept(db, background, sl.parse_inbound(envelope), "slack")
    return {"ok": True, "accepted": accepted}


async def _slack_uninstalled(db: AsyncSession, team: str) -> None:
    from sqlalchemy import delete

    from app.channels.slack import CHANNEL as sl
    from app.models import ChannelInstall

    if not team:
        return
    await db.execute(delete(ChannelInstall).where(ChannelInstall.channel == "slack", ChannelInstall.team_id == team))
    await db.commit()
    sl.forget(team)
    log.info("slack app removed from a workspace")


@router.post("/slack/interactions")
async def slack_interactions(request: Request, background: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    sl = _slack()
    raw = await _slack_raw(request, sl)
    form = dict(parse_qsl(raw.decode("utf-8", "replace")))
    try:
        payload = json.loads(form.get("payload") or "{}")
    except ValueError as exc:
        raise HTTPException(400, "Invalid payload") from exc
    await _accept(db, background, sl.parse_interaction(payload), "slack")
    return {}


@router.get("/slack/install")
async def slack_install(user: User = Depends(current_user)):
    """'Add to Slack': installs the Checkme app in the user's workspace and links them in one step."""
    from app.security import sign_state

    sl = _slack()
    if not sl.oauth_enabled():
        raise HTTPException(400, "Slack install isn't set up on this server (SLACK_CLIENT_ID / SLACK_CLIENT_SECRET).")
    return {"url": sl.install_url(sign_state({"u": str(user.id), "k": "slack-install"}))}


@router.get("/slack/oauth/callback")
async def slack_oauth_callback(request: Request, user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    from datetime import datetime, timezone

    from app.config import get_settings
    from app.models import ChannelInstall
    from app.security import encrypt, load_state

    sl = _slack()
    back = str(get_settings().public_web_url or "").rstrip("/") + "/connectors?channels=slack"
    q = request.query_params
    state = load_state(q.get("state") or "") or {}
    if state.get("k") != "slack-install" or state.get("u") != str(user.id):
        raise HTTPException(400, "This install link has expired. Start again from Connectors.")
    if q.get("error") or not q.get("code"):
        return RedirectResponse(back + "&result=cancelled", status_code=303)
    try:
        info = await sl.exchange(q["code"])
    except service.SendError as exc:
        log.warning("slack oauth exchange failed: %s", exc)
        return RedirectResponse(back + "&result=failed", status_code=303)
    if not info["team_id"] or not info["token"]:
        return RedirectResponse(back + "&result=failed", status_code=303)
    row = await db.get(ChannelInstall, ("slack", info["team_id"]))
    if row is None:
        row = ChannelInstall(channel="slack", team_id=info["team_id"])
        db.add(row)
    row.team_name = info["team_name"]
    row.token_enc = encrypt(info["token"])
    row.meta = {"bot_user_id": info["bot_user_id"], "app_id": info["app_id"]}
    row.installed_by = user.id
    row.updated_at = datetime.now(timezone.utc)
    sl.forget(info["team_id"])
    if info["user_id"]:
        await service.attach(db, user.id, f"{info['team_id']}:{info['user_id']}", info["team_name"], "slack")
    await db.commit()
    return RedirectResponse(back + "&result=installed", status_code=303)


# ---------------------------------------------------------------- Discord


@router.post("/discord/interactions")
async def discord_interactions(request: Request, background: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    """Answers within Discord's 3 seconds: PONG for pings, a deferred ack for commands and buttons, whose replies
    follow through the interaction's webhook."""
    from app.channels.discord import CHANNEL as dc

    if not dc.enabled():
        raise HTTPException(404, "Discord is not configured")
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, "Payload too large")
    if not dc.verify(raw, request.headers.get("x-signature-ed25519"), request.headers.get("x-signature-timestamp")):
        raise HTTPException(401, "invalid request signature")
    try:
        interaction = json.loads(raw or b"{}")
    except ValueError as exc:
        raise HTTPException(400, "Invalid JSON") from exc
    if not isinstance(interaction, dict):
        raise HTTPException(400, "Invalid payload")
    answer = dc.acknowledge(interaction)
    await _accept(db, background, dc.parse_inbound(interaction), "discord")
    return answer


# ---------------------------------------------------------------- Microsoft Teams


@router.post("/teams/messages")
async def teams_messages(request: Request, background: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    import asyncio

    from app.channels.teams import CHANNEL as tm

    if not tm.enabled():
        raise HTTPException(404, "Teams is not configured")
    _, activity = await _json_body(request)
    ok = await asyncio.to_thread(tm.verify, request.headers.get("authorization"), str(activity.get("serviceUrl") or ""))
    if not ok:
        raise HTTPException(401, "Unauthorized")

    async def before(msg):
        if msg.kind == "text":
            await tm.typing(msg.address)

    accepted = await _accept(db, background, tm.parse_inbound(activity), "teams", before)
    return {"ok": True, "accepted": accepted}
