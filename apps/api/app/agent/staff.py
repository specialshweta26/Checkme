from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.llm import chat_complete
from app.models import AdminItem, Automation, Commitment, ScheduledTask
from connector_core.text import clip

log = logging.getLogger(__name__)

STAFF_TOOLS = {
    "today_briefing",
    "ask_inbox",
    "scan_commitments",
    "list_commitments",
    "scan_admin",
    "schedule_task",
    "list_scheduled_tasks",
    "update_scheduled_task",
    "create_automation",
    "update_automation",
    "list_automations",
    "learn_voice",
    "set_reminder",
}


def _now(tz: str) -> datetime:
    try:
        return datetime.now(ZoneInfo(tz or "Asia/Kolkata"))
    except Exception:  # noqa: BLE001
        return datetime.now(ZoneInfo("Asia/Kolkata"))


async def dispatch(db: AsyncSession, user, runtime, tool: str, args: dict, agent=None, session_id=None) -> dict:
    if tool == "today_briefing":
        return await today_briefing(db, user, runtime, agent=agent)
    if tool == "ask_inbox":
        return await ask_inbox(runtime, args.get("question") or "")
    if tool == "scan_commitments":
        return await scan_commitments(db, user, runtime)
    if tool == "list_commitments":
        return await list_commitments(db, user.id)
    if tool == "scan_admin":
        return await scan_admin(db, user, runtime)
    if tool == "set_reminder":
        return await set_reminder(db, user, args, session_id=session_id)
    if tool == "schedule_task":
        return await schedule_task(db, user, args, agent=agent, session_id=session_id)
    if tool == "list_scheduled_tasks":
        return await list_scheduled_tasks(db, user, agent=agent)
    if tool == "update_scheduled_task":
        return await update_scheduled_task(db, user, args)
    if tool == "create_automation":
        return await create_automation(db, user, args, agent=agent)
    if tool == "update_automation":
        return await update_automation(db, user, args)
    if tool == "list_automations":
        return await list_automations(db, user.id, agent_id=getattr(agent, "id", None) if agent is not None else None)
    if tool == "learn_voice":
        return await learn_voice(db, user, runtime, agent=agent)
    return {"error": f"unknown staff tool {tool}"}


async def today_briefing(db, user, runtime, agent=None) -> dict:
    tz = user.timezone or "Asia/Kolkata"
    now = _now(tz)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    events = []
    unread = []
    try:
        events = (await runtime.call("list_events", {"start": start.isoformat(), "end": end.isoformat(), "limit": 12})).get(
            "events"
        ) or []
    except Exception as exc:  # noqa: BLE001
        log.warning("briefing events failed: %s", exc)
    try:
        unread = (await runtime.call("list_messages", {"unread_only": True, "limit": 20})).get("messages") or []
    except Exception as exc:  # noqa: BLE001
        log.warning("briefing unread failed: %s", exc)
    commits = (
        await db.execute(
            select(Commitment).where(Commitment.user_id == user.id, Commitment.status == "open").order_by(Commitment.id.desc()).limit(12)
        )
    ).scalars().all()
    admin = (await db.execute(select(AdminItem).where(AdminItem.user_id == user.id).order_by(AdminItem.id.desc()).limit(8))).scalars().all()
    auto_stmt = select(Automation).where(Automation.user_id == user.id, Automation.enabled.is_(True))
    task_stmt = (
        select(ScheduledTask)
        .where(ScheduledTask.user_id == user.id, ScheduledTask.status.in_(("active", "running")))
        .order_by(ScheduledTask.next_run_at.asc())
        .limit(8)
    )
    owner_id = getattr(agent, "id", None) if agent is not None else None
    if owner_id is not None:
        auto_stmt = auto_stmt.where(Automation.agent_id == owner_id)
        task_stmt = task_stmt.where(ScheduledTask.agent_id == owner_id)
    autos = (await db.execute(auto_stmt)).scalars().all()
    scheduled = (await db.execute(task_stmt)).scalars().all()
    reconnect, prep = [], {}
    try:
        from app.memory_engine import routines

        reconnect = await routines.reconnect(db, user.id)
        for ev in events:
            lines = await routines.meeting_prep(db, user, ev)
            if lines:
                prep[str(ev.get("title") or ev.get("event_id") or "meeting")[:120]] = lines
    except Exception as exc:  # noqa: BLE001 - the briefing still works without memory
        log.warning("briefing memory failed: %s", exc)
    payload = {
        "timezone": tz,
        "now": now.isoformat(),
        "calendar": events,
        "needs_response": [
            {
                "message_id": m.get("message_id"),
                "subject": m.get("subject"),
                "from": m.get("from"),
                "to": m.get("to"),
                "cc": m.get("cc"),
                "recipient_role": m.get("recipient_role") or "to",
                "date": m.get("date"),
            }
            for m in unread
        ],
        "commitments": [_commit(c) for c in commits],
        # From the user's memory (memory_engine/routines.py): who to prepare for, and who has gone quiet.
        "meeting_prep": prep,
        "reconnect": [{k: p[k] for k in ("name", "days_quiet", "mail_out", "meetings", "card")} for p in reconnect],
        "admin": [_admin(a) for a in admin],
        "automations": [{"name": a.name, "trigger": a.trigger, "action": a.action} for a in autos],
        "scheduled_tasks": [
            {
                "title": t.title,
                "schedule": t.schedule_label,
                "next_run": t.next_run_at.isoformat() if t.next_run_at else None,
                "status": t.status,
            }
            for t in scheduled
        ],
    }
    prompt = (
        "You are the user's chief of staff and analyst. Write a detailed daily briefing from this JSON, not a short recap. "
        "Sections: What matters today; Calendar risk; People waiting on a reply (cite subject + message_id); "
        "CC'd to you (recipient_role is cc or bcc — still include these, do not skip them); "
        "Open commitments; Meeting prep (for each meeting in meeting_prep: who is attending, what you know, anything open); "
        "People to reconnect with (reconnect: worked with a lot, quiet for days_quiet days; suggest a short note); "
        "Admin/bills; Insights and risks; Next actions with why they matter. Skip a section that has nothing in it. "
        "Mail where the user is on Cc or Bcc is part of their inbox. Cover it. "
        "Show every time in IST (Asia/Kolkata). Do not invent items.\n\n"
        + clip(json.dumps(payload, default=str), 10000)
    )
    text = await _llm(prompt, 1400)
    return {"briefing": text, **payload}


async def ask_inbox(runtime, question: str) -> dict:
    if not question.strip():
        return {"error": "question is required"}
    found = (await runtime.call("search_messages", {"query": question, "limit": 8})).get("messages") or []
    bodies = []
    for m in found[:5]:
        mid = m.get("message_id")
        if not mid:
            continue
        try:
            full = await runtime.call("get_message", {"message_id": mid})
        except Exception:  # noqa: BLE001
            full = m
        bodies.append(
            {
                "message_id": mid,
                "thread_id": full.get("thread_id") or m.get("thread_id"),
                "subject": full.get("subject") or m.get("subject"),
                "from": full.get("from") or m.get("from"),
                "to": full.get("to") or m.get("to"),
                "cc": full.get("cc") or m.get("cc"),
                "recipient_role": full.get("recipient_role") or m.get("recipient_role") or "to",
                "date": full.get("date") or m.get("date"),
                "body": clip(full.get("body") or m.get("snippet") or "", 1200),
            }
        )
    prompt = (
        f"Answer this question from the user's email, including messages they were CC'd or BCC'd on. "
        f"Cite message_id, subject, and recipient_role for every claim. If unknown, say so.\n"
        f"Question: {question}\n\nEmails:\n{clip(json.dumps(bodies, default=str), 9000)}"
    )
    return {"answer": await _llm(prompt, 600), "sources": bodies}


async def scan_commitments(db, user, runtime) -> dict:
    msgs = (await runtime.call("list_messages", {"limit": 20})).get("messages") or []
    prompt = (
        "Extract open commitments, promises, and pending decisions from these emails. "
        'Return JSON {"items":[{"text":"","counterparty":"","due":"ISO or empty","message_id":"","thread_id":""}]}.\n'
        + clip(json.dumps(msgs, default=str), 8000)
    )
    raw = await _llm(prompt, 500, json_mode=True)
    items = _json_items(raw)
    saved = []
    for item in items[:20]:
        row = Commitment(
            user_id=user.id,
            connector_id=getattr(runtime, "id", None),
            text=(item.get("text") or "")[:500],
            counterparty=(item.get("counterparty") or "")[:320],
            message_id=item.get("message_id") or "",
            thread_id=item.get("thread_id") or "",
            status="open",
        )
        if item.get("due"):
            try:
                from connector_core.calendar import parse_iso

                row.due_at = parse_iso(item["due"])
            except Exception:  # noqa: BLE001
                pass
        if row.text:
            db.add(row)
            saved.append(item)
    await db.commit()
    return {"added": len(saved), "items": saved}


async def list_commitments(db, user_id) -> dict:
    rows = (
        await db.execute(select(Commitment).where(Commitment.user_id == user_id, Commitment.status == "open").order_by(Commitment.id.desc()).limit(30))
    ).scalars().all()
    return {"commitments": [_commit(r) for r in rows]}


async def scan_admin(db, user, runtime) -> dict:
    found = (await runtime.call("search_messages", {"query": "invoice OR receipt OR subscription OR bill OR renewal", "limit": 15})).get(
        "messages"
    ) or []
    prompt = (
        "Extract receipts, invoices, bills, and subscription renewals. "
        'Return JSON {"items":[{"kind":"invoice|receipt|bill|subscription","vendor":"","amount":"","due":"ISO date or empty","message_id":"","notes":""}]}.\n'
        + clip(json.dumps(found, default=str), 8000)
    )
    items = _json_items(await _llm(prompt, 500, json_mode=True))
    saved = []
    for item in items[:20]:
        row = AdminItem(
            user_id=user.id,
            kind=(item.get("kind") or "invoice")[:40],
            vendor=(item.get("vendor") or "")[:200],
            amount=(item.get("amount") or "")[:40],
            message_id=item.get("message_id") or "",
            notes=(item.get("notes") or "")[:500],
        )
        if item.get("due"):  # a due date makes the bill a nudge before it's due (docs/NUDGES.md)
            try:
                from connector_core.calendar import parse_iso

                row.due_at = parse_iso(item["due"])
            except Exception:  # noqa: BLE001
                pass
        db.add(row)
        saved.append(item)
    await db.commit()
    return {"added": len(saved), "items": saved}


async def _link_goal(db, user, args: dict, kind: str, ref: str, title: str) -> None:
    """Show a reminder or routine made for a goal under that goal (docs/GOALS.md)."""
    if args.get("goal_id"):
        from app.goals import coach

        await coach.link(db, user.id, str(args["goal_id"]), kind, ref, title)


def _ids(value) -> list[int]:
    """Reminder ids as a model may give them: 12, "12" or [12, "13"]."""
    given = value if isinstance(value, (list, tuple)) else [value]
    return [int(x) for x in given if str(x).strip().isdigit()]


async def set_reminder(db, user, args: dict, session_id=None) -> dict:
    """A plain reminder: at the time, Lumio notifies the user (app, desktop, their default channel). No work runs.
    Reminders already set close to that time are shown to the assistant first: only it can tell whether they mean the same."""
    from app.nudges import service as nudges
    from app.nudges.routes import reminder_time

    def shown(row) -> dict:
        local = row.notify_at.astimezone(nudges.zone(user.timezone or ""))
        return {"id": row.id, "text": row.title, "at": local.isoformat(), "day": f"{local:%A %d %B %Y}"}

    replaces = next(iter(_ids(args.get("replaces"))), None)
    if args.get("replaces") and replaces is None:
        return {"error": "replaces takes the id of a reminder that is waiting."}
    try:
        minutes = args.get("in_minutes")
        at = reminder_time(user, args.get("when"), int(minutes) if minutes not in (None, "") else None, nudges.now_utc())
        href = f"/chat?c={session_id}" if session_id else ""
        row = await nudges.set_reminder(db, user, str(args.get("text") or ""), at, href=href,
                                        source={"session_id": str(session_id)} if session_id else {},
                                        replaces=replaces, different_from=_ids(args.get("different_from")))  # fmt: skip
    except nudges.AlreadySet as exc:
        return {"created": False, "already_set": [shown(r) for r in exc.rows],
                "note": "Nothing was set yet: the user already has these around that time. Compare what they are for, not their words. "
                        "If one already covers this, you are done: tell the user it is set. If this changes one (its time or text), call again "
                        "with replaces = its id. If it is about something else, call again with different_from = the ids above."}  # fmt: skip
    except ValueError as exc:
        return {"error": str(exc)}
    await _link_goal(db, user, args, "reminder", str(row.id), row.title)
    return {"created": replaces is None, **({"changed": True} if replaces else {}), "reminder": shown(row),
            "note": "The user can see, snooze or cancel it from the bell in the app."}  # fmt: skip


async def schedule_task(db, user, args: dict, agent=None, session_id=None) -> dict:
    from app.tasks.service import create_from_prompt

    prompt = (args.get("prompt") or "").strip()
    if not prompt:
        return {"error": "prompt is required"}
    name = (args.get("agent_name") or "").strip()
    if name:
        from app.agents.service import find_agent_by_name

        named = await find_agent_by_name(db, user, name)
        if named is None:
            return {"error": f"No agent named {name}. Leave agent_name empty to schedule it on yourself."}
        agent = named
    try:
        task = await create_from_prompt(
            db,
            user,
            prompt,
            agent_id=getattr(agent, "id", None) if agent is not None else None,
            chat_session_id=session_id,
        )
    except ValueError as exc:
        return {"error": str(exc)}
    await _link_goal(db, user, args, "routine", str(task.get("id") or ""), task.get("title") or prompt)
    return {"created": True, "task": task}


async def list_scheduled_tasks(db, user, agent=None) -> dict:
    from app.tasks.service import list_tasks

    agent_id = getattr(agent, "id", None) if agent is not None else None
    return {"tasks": await list_tasks(db, user, agent_id=agent_id)}


async def update_scheduled_task(db, user, args: dict) -> dict:
    from app.tasks.service import set_status

    raw = str(args.get("task_id") or "").strip()
    if raw.isdigit():  # an automation's id (list_automations): scheduled tasks have UUIDs
        status = str(args.get("status") or "").lower()
        change = {"automation_id": raw}
        if status in ("active", "paused"):
            change["enabled"] = status == "active"
        return await update_automation(db, user, {**args, **change})
    try:
        task_id = uuid.UUID(str(args.get("task_id") or ""))
        return await set_status(db, user, task_id, args.get("status") or "")
    except (KeyError, ValueError) as exc:
        return {"error": str(exc) if str(exc) != "task" else "task not found"}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:200]}


async def _routine_owner(db, user, agent):
    if agent is not None and getattr(agent, "id", None):
        return agent
    from app.agents.service import ensure_default_agent

    return await ensure_default_agent(db, user)


async def create_automation(db, user, args: dict, agent=None) -> dict:
    trigger_type = str(args.get("trigger_type") or "schedule").strip().lower()
    if trigger_type == "webhook":
        from app.automations.service import create_webhook

        owner = agent
        agent_name = (args.get("agent_name") or "").strip()
        if agent_name:
            from app.agents.service import find_agent_by_name

            owner = await find_agent_by_name(db, user, agent_name)
            if owner is None:
                return {"error": f"No agent named {agent_name}."}
        try:
            hook = await create_webhook(
                db,
                user,
                name=args.get("name") or "Webhook automation",
                trigger=args.get("trigger") or args.get("event_name") or "",
                condition=args.get("condition") or "",
                action=args.get("action") or "",
                agent_id=getattr(owner, "id", None) if owner is not None else None,
                requires_approval=_as_bool(args.get("requires_approval", True)) is not False,
            )
        except ValueError as exc:
            return {"error": str(exc)}
        return {
            "created": True,
            "trigger_type": "webhook",
            "automation": {k: v for k, v in hook.items() if k not in {"secret"}},
            "secret": hook["secret"],
            "note": "Copy the secret now; it is shown only once. Send it in the X-Checkme-Secret header. The event name must match X-Event-Type. Include a stable Idempotency-Key to avoid duplicate runs.",
        }
    if trigger_type == "source":
        from types import SimpleNamespace
        from app.automations import sources

        try:
            cfg = sources.Source.model_validate(args.get("source") or {})
        except ValueError:
            return {"error": "Supply a watch source and structured conditions."}
        if cfg.token or cfg.signing_key or cfg.kind == "shopify":
            return {
                "error": "Set up authenticated feeds or Shopify under Routines → Watches. Never put secrets in chat."
            }
        try:
            made = await sources.create(
                db,
                user,
                agent,
                SimpleNamespace(
                    name=str(args.get("name") or cfg.kind.title() + " watch"),
                    source=cfg,
                    action=str(args.get("action") or ""),
                    every_minutes=args.get("every_minutes", 60),
                ),
            )
        except ValueError as exc:
            return {"error": str(exc)}
        made.pop("secret", None)
        return {
            "created": True,
            "automation": made,
            "note": "Polling enabled. For custom webhooks, generate a secret in Routines → Watches. Sensitive actions require approval.",
        }
    if trigger_type in {"mail", "meeting", "page", "inbox"}:
        from app.automations.triggers import create_trigger

        try:
            made = await create_trigger(
                db,
                user,
                trigger_type=trigger_type,
                name=args.get("name") or f"{trigger_type.title()} {'watch' if trigger_type in ('page', 'inbox') else 'automation'}",
                trigger=args.get("trigger"),
                condition=args.get("condition") or "",
                action=args.get("action") or "",
                agent=agent,
                every_minutes=args.get("every_minutes"),
                requires_approval=_as_bool(args.get("requires_approval", True)) is not False,
            )
        except ValueError as exc:
            return {"error": str(exc)}
        note = "It asks the user before any sensitive action."
        if not made.get("requires_approval", True):
            note = ("It sends to the user directly without asking. Anything for someone else, or any change or delete, "
                    "still asks first.")
        if trigger_type == "page":
            note = "The first check records the page; you wake up when it changes (or when the phrase appears). " + note
        return {"created": True, "trigger_type": trigger_type, "automation": made, "note": note}
    if trigger_type != "schedule":
        return {"error": "trigger_type must be 'schedule', 'webhook', 'mail', 'meeting', 'page' or 'inbox'."}
    owner = await _routine_owner(db, user, agent)
    row = Automation(
        user_id=user.id,
        agent_id=owner.id,
        name=(args.get("name") or "Untitled")[:200],
        trigger=args.get("trigger") or "",
        trigger_type="schedule",
        condition=args.get("condition") or "",
        action=args.get("action") or "",
        requires_approval=_as_bool(args.get("requires_approval", True)) is not False,
        enabled=True,
    )
    db.add(row)
    await db.commit()
    out = {
        "id": row.id,
        "name": row.name,
        "trigger": row.trigger,
        "action": row.action,
        "requires_approval": row.requires_approval,
        "agent_id": str(owner.id),
    }
    text = " ".join(part for part in (row.name, row.trigger, row.action) if part).strip()
    if text:
        try:
            from app.tasks.service import create_from_prompt

            scheduled = await create_from_prompt(db, user, text, require_time=True, agent_id=owner.id)
            if scheduled:
                out["scheduled_task"] = scheduled
        except Exception as exc:  # noqa: BLE001
            out["schedule_note"] = str(exc)[:200]
    return out


def _as_bool(value) -> bool | None:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "yes", "1", "on"):
        return True
    if text in ("false", "no", "0", "off"):
        return False
    return None


async def update_automation(db, user, args: dict) -> dict:
    """Change one of the user's automations (list_automations ids): turn it on or off, ask first or send directly,
    edit its action, condition or trigger, or delete it."""
    try:
        automation_id = int(str(args.get("automation_id") or args.get("id") or "").strip())
    except ValueError:
        return {"error": "automation_id must be the number list_automations shows."}
    row = await db.get(Automation, automation_id)
    if row is None or row.user_id != user.id:
        return {"error": "automation not found"}
    if _as_bool(args.get("delete")):
        name = row.name
        await db.delete(row)
        await db.commit()
        return {"deleted": True, "id": automation_id, "name": name}
    if getattr(row, "trigger_type", "") == "source" and any(k in args for k in ("trigger","condition","requires_approval")):
        return {"error":"Create a new source watch to change filters. Approval stays enabled."}
    changed = []
    enabled = _as_bool(args.get("enabled")) if "enabled" in args else None
    if enabled is not None:
        row.enabled = enabled
        changed.append("enabled")
    approval = _as_bool(args.get("requires_approval")) if "requires_approval" in args else None
    note = ""
    if approval is not None:
        kind = getattr(row, "trigger_type", "schedule") or "schedule"
        if approval is False and kind in ("page", "inbox"):
            note = "Page and inbox watches always ask first."
        else:
            row.requires_approval = approval
            changed.append("requires_approval")
    for field, limit in (("action", 8000), ("condition", 4000), ("name", 200)):
        if isinstance(args.get(field), str) and args[field].strip():
            setattr(row, field, args[field].strip()[:limit])
            changed.append(field)
    if args.get("trigger") not in (None, ""):
        kind = getattr(row, "trigger_type", "schedule") or "schedule"
        if kind == "meeting":
            from app.automations.triggers import minutes_before

            row.trigger = str(minutes_before(args["trigger"]))
        else:
            row.trigger = str(args["trigger"]).strip()[:200]
        changed.append("trigger")
    if not changed:
        return {"error": note or "Nothing to change: pass enabled, requires_approval, action, condition, trigger, name or delete."}
    await db.commit()
    out = {
        "updated": True,
        "changed": changed,
        "automation": {
            "id": row.id, "name": row.name, "trigger_type": getattr(row, "trigger_type", "schedule"), "trigger": row.trigger,
            "enabled": row.enabled, "requires_approval": row.requires_approval,
        },
    }  # fmt: skip
    if note:
        out["note"] = note
    if not row.requires_approval:
        out["note"] = ("It sends to the user directly without asking. Anything for someone else, or any change or delete, "
                       "still asks first.")  # fmt: skip
    return out


async def list_automations(db, user_id, agent_id=None) -> dict:
    stmt = select(Automation).where(Automation.user_id == user_id).order_by(Automation.id.desc())
    if agent_id is not None:
        stmt = stmt.where(Automation.agent_id == agent_id)
    rows = (await db.execute(stmt)).scalars().all()
    return {
        "automations": [
            {
                "id": r.id,
                "name": r.name,
                "trigger": r.trigger,
                "trigger_type": getattr(r, "trigger_type", "schedule") or "schedule",
                "condition": r.condition,
                "action": r.action,
                "requires_approval": r.requires_approval,
                "enabled": r.enabled,
                "agent_id": str(r.agent_id) if r.agent_id else None,
                "webhook_url": (
                    f"{get_settings().public_web_url}/api/webhooks/{r.id}"
                    if getattr(r, "trigger_type", "") == "webhook"
                    else None
                ),
            }
            for r in rows
        ]
    }


async def learn_voice(db, user, runtime, agent=None) -> dict:
    sent = (await runtime.call("search_messages", {"query": "in:sent", "limit": 12})).get("messages") or []
    if not sent:
        sent = (await runtime.call("list_messages", {"folder": "sent", "limit": 12})).get("messages") or []
    prompt = (
        "Describe this person's email voice in 8 short bullets: tone, greeting, sign-off, how they address clients vs teammates, "
        "formality, typical length, phrases to use, phrases to avoid. This becomes a writing twin.\n"
        + clip(json.dumps(sent, default=str), 8000)
    )
    voice = await _llm(prompt, 400)
    from app.agent.memory import upsert_core

    owner = await _routine_owner(db, user, agent)
    await upsert_core(db, user.id, "voice", voice, owner.id)
    return {"voice": voice}


def _commit(c: Commitment) -> dict:
    return {
        "id": c.id,
        "text": c.text,
        "counterparty": c.counterparty,
        "due_at": c.due_at.isoformat() if c.due_at else None,
        "message_id": c.message_id,
        "status": c.status,
    }


def _admin(a: AdminItem) -> dict:
    return {"kind": a.kind, "vendor": a.vendor, "amount": a.amount, "due_at": a.due_at.isoformat() if a.due_at else None, "message_id": a.message_id, "notes": a.notes}


def _json_items(raw: str) -> list[dict]:
    try:
        data = json.loads(raw)
        items = data.get("items") if isinstance(data, dict) else data
        return [i for i in (items or []) if isinstance(i, dict)]
    except Exception:  # noqa: BLE001
        return []


async def _llm(prompt: str, max_tokens: int, json_mode: bool = False) -> str:
    kwargs = {}
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    try:
        resp = await chat_complete([{"role": "user", "content": prompt}], max_tokens=max_tokens, **kwargs)
        return (resp.choices[0].message.content or "").strip()
    except Exception as exc:  # noqa: BLE001
        log.warning("staff llm failed: %s", exc)
        return ""
