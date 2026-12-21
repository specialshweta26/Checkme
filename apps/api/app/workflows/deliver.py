"""Delivering a finished run's result (docs/AGENT_BUILDER.md phase 5).

options["deliver"] = {"on": always | success | failure, "email": bool, "channel": bool, "channels": [ids],
                      "slack": {enc, hint}, "teams": {enc, hint}, "webhook": {url, secret_enc}}

- channel: to the user's default messaging channel (WhatsApp, Telegram, ...; docs/CHANNELS.md).

- channels: to the user's own linked account on each named channel (slack, teams, telegram, whatsapp, ...).
- teams: a Microsoft Teams incoming webhook or Workflows webhook (stored encrypted), as an adaptive card.
- email: to the user's own sign-in address only, through the mail Lumio itself sends (app/auth/mailer.py).
- slack: a Slack incoming-webhook URL (stored encrypted), as one message.
- webhook: a signed JSON POST to an https URL that resolves to a public address: header
  X-Lumio-Signature: sha256=<HMAC of the body with the workflow's delivery secret>. Redirects aren't followed.

Each attempt is recorded on the run (meta["deliveries"]). A failed delivery never fails the run.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

STATUS_WORD = {"succeeded": "finished", "failed": "failed", "needs_approval": "is waiting for your approval"}
TIMEOUT_S = 15


def wanted(deliver: dict, status: str) -> bool:
    on = (deliver or {}).get("on") or "always"
    if status not in STATUS_WORD:
        return False
    return on == "always" or (on == "success" and status == "succeeded") or (on == "failure" and status == "failed")


def run_link(wf_id, run_id) -> str:
    from app.config import get_settings

    return f"{get_settings().public_web_url}/workflows?id={wf_id}&run={run_id}"


def payload(wf: dict, run: dict) -> dict:
    return {
        "event": "workflow.run.finished",
        "workflow_id": str(wf["id"]),
        "workflow": wf["name"],
        "run_id": str(run["id"]),
        "status": run["status"],
        "trigger": run.get("trigger"),
        "output": (run.get("output") or "")[:20000],
        "error": run.get("error") or "",
        "finished_at": run.get("finished_at"),
        "url": run_link(wf["id"], run["id"]),
    }


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def _post(url: str, body: bytes, headers: dict, transport=None) -> tuple[bool, str]:
    import httpx

    async with httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False, transport=transport) as client:
        resp = await client.post(url, content=body, headers={"Content-Type": "application/json", "User-Agent": "Lumio-Workflows/1.0", **headers})
    return 200 <= resp.status_code < 300, f"HTTP {resp.status_code}"


async def deliver(deliver_opts: dict, user: Any, wf: dict, run: dict, *, transport=None) -> list[dict]:
    """Send the run's result everywhere the workflow asks. Returns what happened, one entry per destination."""
    from app.security import decrypt

    if not wanted(deliver_opts, run.get("status") or ""):
        return []
    out: list[dict] = []
    data = payload(wf, run)
    word = STATUS_WORD.get(run["status"], run["status"])
    now = datetime.now(timezone.utc).isoformat()
    if deliver_opts.get("email"):
        from app.auth import mailer

        to = str(getattr(user, "email", "") or "")
        if not mailer.configured():
            out.append({"to": "email", "ok": False, "detail": "Email isn't set up on this server.", "at": now})
        elif not to:
            out.append({"to": "email", "ok": False, "detail": "Your account has no email address.", "at": now})
        else:
            lines = [f'The workflow "{wf["name"]}" {word}.']
            if run.get("error"):
                lines.append(f"Error: {run['error'][:500]}")
            if run.get("output"):
                lines.append(run["output"][:6000])
            text, page = mailer.render(f"{wf['name']}: run {word}", lines, "Open the run", data["url"])
            ok = await mailer.send(to, f"Workflow {word}: {wf['name']}"[:150], text, page)
            out.append({"to": "email", "ok": bool(ok), "detail": "Sent to your email." if ok else "The email couldn't be sent.", "at": now})
    if deliver_opts.get("channel"):
        out.append(await _to_channel(user, wf, run, word, data["url"], now))
    for channel in deliver_opts.get("channels") or []:
        out.append(await _to_channel(user, wf, run, word, data["url"], now, channel))
    slack = deliver_opts.get("slack") or {}
    if slack.get("enc"):
        url = decrypt(slack["enc"]) or ""
        text = f"*{wf['name']}* {word}.\n" + ((run.get("output") or run.get("error") or "")[:2800]) + f"\n<{data['url']}|Open the run>"
        try:
            ok, detail = await _post(url, json.dumps({"text": text}).encode(), {}, transport)
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, type(exc).__name__
        out.append({"to": "slack", "ok": ok, "detail": detail, "at": now})
    teams = deliver_opts.get("teams") or {}
    if teams.get("enc"):
        url = decrypt(teams["enc"]) or ""
        try:
            ok, detail = await _post(url, json.dumps(teams_card(wf["name"], word, run, data["url"])).encode(), {}, transport)
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, type(exc).__name__
        out.append({"to": "teams", "ok": ok, "detail": detail, "at": now})
    hook = deliver_opts.get("webhook") or {}
    if hook.get("url"):
        from app.connectors.urlsafety import UnsafeUrl, validate_public_url

        body = json.dumps(data, ensure_ascii=False).encode()
        try:
            if transport is None:
                await validate_public_url(hook["url"])
            secret = decrypt(hook.get("secret_enc")) or ""
            ok, detail = await _post(hook["url"], body, {"X-Lumio-Signature": sign(secret, body), "X-Lumio-Event": data["event"]}, transport)
        except UnsafeUrl as exc:
            ok, detail = False, f"Refused: {exc}"
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, type(exc).__name__
        out.append({"to": "webhook", "ok": ok, "detail": detail, "at": now})
    return out


CHANNEL_DETAIL = {
    "sent": "Sent to your default channel.",
    "queued": "Held until you next message the channel (its reply window is closed).",
    "off": "No default channel is set (Connectors → Messaging channels).",
    "unlinked": "Your default channel isn't connected any more.",
    "failed": "The channel message couldn't be sent.",
}


def teams_card(name: str, word: str, run: dict, url: str) -> dict:
    """The message a Teams webhook takes: one adaptive card."""
    body = [{"type": "TextBlock", "text": f"{name} {word}", "weight": "Bolder", "size": "Medium", "wrap": True},
            {"type": "TextBlock", "text": (run.get("output") or run.get("error") or "Done.")[:6000], "wrap": True}]  # fmt: skip
    return {
        "type": "message",
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "content": {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard", "version": "1.4",
                        "body": body, "actions": [{"type": "Action.OpenUrl", "title": "Open the run", "url": url}]},
        }],
    }  # fmt: skip


async def _to_channel(user: Any, wf: dict, run: dict, word: str, url: str, now: str, channel: str = "") -> dict:
    from app.channels.service import notify_user
    from app.db import SessionLocal

    text = f"**{wf['name']}** {word}.\n" + ((run.get("output") or run.get("error") or "")[:2800]) + f"\n\n{url}"
    async with SessionLocal() as db:
        result = await notify_user(db, user.id, text, channel=channel)
        await db.commit()
    detail = CHANNEL_DETAIL.get(result, result)
    if channel:
        detail = {"sent": "Sent.", "unlinked": "This channel isn't linked to your account (Connectors → Messaging channels)."}.get(result, detail)
    return {"to": channel or "channel", "ok": result in {"sent", "queued"}, "detail": detail, "at": now}
