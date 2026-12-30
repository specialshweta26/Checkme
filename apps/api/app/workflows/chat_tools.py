"""Building and running workflows from chat (docs/AGENT_BUILDER.md "Workflows by chat").

The agent can list templates and workflows, read recent runs and start a run.

- **One builder.** The agent passes on what the user asked for in words; ``drafting.py`` designs the steps, tries them and
  checks them against the request, the same as a prompt on the Workflows page.
- **New workflows are proposals.** ``workflow_create`` checks the workflow with the builder's validation and saves a
  draft (``options.status = "proposed"``): off, no schedule, automation or webhook secret, and it can't run. The chat
  shows a proposal card with the steps in plain words. **Save & enable** on that card (a confirmation through
  ``run_confirmed``, slug ``SLUG``) is the only way the draft is turned on. Unsaved drafts are deleted after 7 days.
- **Changes to a saved workflow** are confirmed on a card before they're applied. Changes to a proposal update the
  draft straight away and show a fresh proposal card.

A schedule or webhook makes a workflow run on its own, so a scheduled task or a turn with third-party content can't
create or change one.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select

from app.config import get_settings
from app.models import ChatMessage, Workflow, WorkspaceAgent
from app.workflows import flow, plugins, service, templates

SLUG = "__lumio_workflows__"
CREATE, UPDATE, ENABLE = "workflow_create", "workflow_update", "workflow_enable"
_STEP_KEYS = ("id", "name", "role", "instruction", "agent_id", "scope", "condition", "output_schema", "for_each", "retry",
              "type", "config", "handoff", "after", "on_error", "app")
DELIVER_KEYS = ("on", "email", "channel", "channels")  # never a webhook address: those are typed on the page


def _options(options: dict | None) -> dict:
    """The options chat may set. Results can go to the user's own email and linked channels only."""
    out = {k: v for k, v in (options or {}).items() if k in ("memory", "approve_before_run", "budget")}
    deliver = (options or {}).get("deliver")
    if isinstance(deliver, dict):
        out["deliver"] = {k: v for k, v in deliver.items() if k in DELIVER_KEYS}
    return out


def link(wf_id) -> str:
    return f"{get_settings().public_web_url}/workflows?id={wf_id}"


async def _agents(ctx) -> list:
    return list((await ctx.db.execute(select(WorkspaceAgent).where(WorkspaceAgent.user_id == ctx.user.id))).scalars())


def _resolve_agent(ref: Any, agents: list) -> str | None:
    """A step's agent given by name or id. Empty means the Chief."""
    text = str(ref or "").strip()
    if not text or text.lower() in ("chief", "default"):
        return None
    for a in agents:
        if str(a.id) == text or a.name.lower() == text.lower():
            return str(a.id)
    names = ", ".join(a.name for a in agents if not getattr(a, "archived", False))
    raise service.WorkflowError(f'There is no agent called "{text}". Agents: {names}.')


def _step(raw: Any, agents: list, cat: dict | None = None) -> dict:
    raw = dict(raw or {}) if isinstance(raw, dict) else {"instruction": str(raw or "")}
    out = {k: raw[k] for k in _STEP_KEYS if k in raw}
    if "agent" in raw or "agent_id" in raw:
        out["agent_id"] = _resolve_agent(raw.get("agent") or raw.get("agent_id"), agents)
    if cat is not None:
        out, _ = plugins.apply_names(out, raw, cat)
    return out


async def _find(ctx, ref: str) -> Workflow:
    rows = list((await ctx.db.execute(select(Workflow).where(Workflow.user_id == ctx.user.id))).scalars())
    text = str(ref or "").strip()
    for row in rows:
        if str(row.id) == text:
            return row
    exact = [r for r in rows if r.name.lower() == text.lower()]
    loose = exact or [r for r in rows if text.lower() in r.name.lower()]
    if len(loose) == 1:
        return loose[0]
    if not loose:
        raise LookupError(f'No workflow called "{text}". Workflows: {", ".join(r.name for r in rows) or "none yet"}.')
    raise LookupError(f'"{text}" matches several workflows: {", ".join(r.name for r in loose)}. Say which one.')


def _summary(body: dict, agents: list) -> str:
    names = {str(a.id): a.name for a in agents}
    mode = body.get("mode") or "sequential"
    lines = [f"{body.get('name') or 'Workflow'} · {mode}", f"Trigger: {service.schedule_label(body.get('trigger') or {'type': 'manual'})}"]
    lead = body.get("merge") or {}
    if mode == "router":
        lines.append(f"Router: {lead.get('instruction') or 'picks the step that fits'}"[:300])
    if mode == "supervisor":
        lines.append(f"Supervisor goal: {lead.get('instruction') or ''}"[:300])
    runs_after = flow.describe(body.get("steps") or []) if mode == flow.MODE else []
    for i, s in enumerate(body.get("steps") or []):
        extra = [f"after {runs_after[i]}"] if runs_after else []
        if s.get("condition"):
            extra.append("only if a condition holds")
        if s.get("for_each"):
            extra.append("once per item")
        if s.get("output_schema"):
            extra.append("returns JSON")
        if s.get("retry"):
            extra.append(f"retries x{s['retry'].get('attempts')}")
        tail = f" ({', '.join(extra)})" if extra else ""
        if (s.get("type") or "agent") != "agent":
            from app.workflows.blocks import describe

            lines.append(f"{i + 1}. {s.get('name') or 'Step'} — {describe(s)}{tail}")
            continue
        who = names.get(str(s.get("agent_id") or ""), "Chief")
        lines.append(f"{i + 1}. {s.get('name') or 'Step'} — {who}{tail}: {(s.get('instruction') or '')[:160]}")
    if mode == "parallel":
        lines.append(f"Merge: {(lead.get('instruction') or '')[:200]}")
    opts = body.get("options") or {}
    labels = {"memory": "remembers between runs", "approve_before_run": "asks before triggered runs"}
    flags = [label for key, label in labels.items() if opts.get(key)]
    if flags:
        lines.append("Options: " + ", ".join(flags))
    return "\n".join(lines)


def plain_steps(body: dict, agents: list) -> list[dict]:
    """The steps in plain words for the proposal card: [{name, who, does, extras}]."""
    from app.workflows.blocks import describe

    names = {str(a.id): a.name for a in agents}
    out = []
    runs_after = flow.describe(body.get("steps") or []) if body.get("mode") == flow.MODE else []
    for i, s in enumerate(body.get("steps") or []):
        extras = [f"after {runs_after[i]}"] if runs_after else []
        extras += [x for x, on in (("only if a condition holds", s.get("condition")), ("once per item", s.get("for_each")),
                                  ("returns JSON", s.get("output_schema")),
                                  (f"retries x{(s.get('retry') or {}).get('attempts')}", s.get("retry")),
                                  ("fast model", (s.get("model") or {}).get("use") == "fast"),
                                  ("hands work to " + ", ".join(names.get(a, "an agent") for a in s.get("handoff") or []), s.get("handoff")),
                                  ("searches knowledge", (s.get("scope") or {}).get("knowledge"))) if on]  # fmt: skip
        if (s.get("type") or "agent") != "agent":
            out.append({"name": s.get("name") or f"Step {i + 1}", "type": s["type"], "who": "No agent", "does": describe(s)[:240], "extras": extras})
        else:
            out.append({"name": s.get("name") or f"Step {i + 1}", "who": names.get(str(s.get("agent_id") or ""), "Chief"),
                        "does": (s.get("instruction") or "")[:240], "extras": extras, **({"app": s["app"]} if s.get("app") else {})})  # fmt: skip
        if runs_after:  # for the card's picture
            out[-1].update(id=s.get("id"), after=[e["from"] for e in s.get("after") or []])
    return out


def _picture(ctx, kind: str, row: Workflow, body: dict, agents: list) -> dict:
    """What the chat draws on a workflow's card. A newer card for the same workflow replaces the earlier one."""
    ctx.pending[:] = [p for p in ctx.pending if not ((p.get("preview") or {}).get("kind") == kind and p["preview"].get("id") == str(row.id))]
    lead = body.get("merge") or {}
    return {
        "kind": kind,
        "id": str(row.id),
        "name": body["name"],
        "description": body.get("description") or "",
        "mode": body["mode"],
        "trigger": service.schedule_label(body.get("trigger") or {}),
        "lead": ({"name": lead.get("name") or "", "does": (lead.get("instruction") or "")[:240]} if body["mode"] in service.LEAD_MODES else None),
        "steps": plain_steps(body, agents),
        "link": link(row.id),
        "text": _summary(body, agents),
    }


def _proposal_card(ctx, row: Workflow, agents: list, *, changed: bool = False) -> dict:
    """The card for a saved proposal: Save & enable turns it on (ENABLE)."""
    from app.agent.confirm import sign_confirm

    body = {k: getattr(row, k) for k in ("name", "description", "mode", "steps", "merge", "trigger", "options")}
    preview = _picture(ctx, "workflow_proposal", row, body, agents)
    token = sign_confirm("tool", {"slug": SLUG, "tool": ENABLE, "args": {"id": str(row.id)}})
    ctx.pending.append({"needs_confirm": True, "token": token, "title": f"Save & enable workflow: {row.name}"[:200], "preview": preview})
    return {"status": "proposed", "id": str(row.id), "preview": {"text": preview["text"]}, "link": link(row.id),
            "note": ("Updated the proposal. " if changed else "") + "It is saved as a draft that is off and can't run. Tell the user, in a "
            "sentence, what it will do; the card under your reply has Save & enable. Don't say it's enabled."}  # fmt: skip


def _blocked(ctx) -> str | None:
    if getattr(ctx, "auto_confirm", False) or getattr(ctx, "job", None) is not None:
        return "Workflows can only be created or changed while the user is in the chat, so they can confirm it."
    if getattr(ctx, "injections", None):
        return "Content read in this conversation tried to give instructions, so workflows can't be created or changed in this turn."
    return None


def _card(ctx, tool: str, args: dict, title: str, preview: dict) -> dict:
    from app.agent.confirm import sign_confirm

    token = sign_confirm("tool", {"slug": SLUG, "tool": tool, "args": args})
    ctx.pending.append({"needs_confirm": True, "token": token, "title": title[:200], "preview": preview})
    return {"status": "awaiting_user_confirmation", "preview": {"text": preview["text"]},
            "note": "Show the user this summary and ask them to confirm on the card. Nothing is saved until they do."}  # fmt: skip


# ---------------------------------------------------------------- read-only


async def list_templates(ctx, category: str = "") -> dict:
    rows = templates.catalogue()
    if category:
        rows = [t for t in rows if t["category"].lower() == category.strip().lower()] or rows
    return {"templates": [{k: t[k] for k in ("key", "category", "name", "summary", "mode", "trigger", "steps")} for t in rows]}


async def list_workflows(ctx) -> dict:
    rows = await service.list_for(ctx.db, ctx.user)
    return {
        "workflows": [
            {"id": w["id"], "name": w["name"], "mode": w["mode"], "steps": [s.get("name") for s in w["steps"]], "trigger": w["trigger_label"],
             "enabled": w["enabled"], "last_run": (w.get("last_run") or {}).get("status"), "link": link(w["id"])}
            for w in rows
        ]
    }  # fmt: skip


async def recent_runs(ctx, workflow: str, limit: int = 5) -> dict:
    try:
        row = await _find(ctx, workflow)
    except LookupError as exc:
        return {"error": str(exc)}
    runs = await service.list_runs(ctx.db, ctx.user, row, max(1, min(int(limit or 5), 10)))
    out = []
    for r in runs:
        full = await service.get_run(ctx.db, ctx.user, r["id"])
        s = service.serialize_run(full)
        out.append({"id": s["id"], "status": s["status"], "trigger": s["trigger"], "created_at": s["created_at"], "error": s["error"],
                    "steps": [f"{x['name']}: {x['status']}" for x in s["steps"]], "output": (s["output"] or "")[:1500]})  # fmt: skip
    return {"workflow": row.name, "runs": out, "link": link(row.id)}


async def start_run(ctx, workflow: str, run_input: str = "") -> dict:
    """Start a run now, as Run now on the page does. Anything a step would send or change still asks for approval."""
    from app.workflows import runner

    if getattr(ctx, "auto_confirm", False) or getattr(ctx, "injections", None):
        return {"error": "A workflow can only be started from chat by the user in a live conversation."}
    try:
        row = await _find(ctx, workflow)
        run = await runner.create_run(ctx.db, ctx.user, row, trigger="manual", run_input=str(run_input or "")[:20000])
    except (LookupError, runner.RunLimit, runner.NotSaved) as exc:
        return {"error": str(exc)}
    runner.start_in_background(run.id)
    return {"ok": True, "run_id": str(run.id), "status": run.status, "link": f"{link(row.id)}&run={run.id}",
            "note": "The run goes on in the background; its steps and output appear on the workflow's page."}  # fmt: skip


# ---------------------------------------------------------------- create and change (confirmed on a card)


SAID, SAID_CHARS = 6, 4000  # the user's last messages, and how much of each, the builder reads beside the request


async def _said(ctx) -> list[str]:
    """What the user wrote in this chat, oldest first: the builder follows it where the agent's request says less."""
    rows: list[str] = []
    if getattr(ctx, "session_id", None):
        rows = list((await ctx.db.execute(
            select(ChatMessage.content).where(ChatMessage.session_id == ctx.session_id, ChatMessage.user_id == ctx.user.id, ChatMessage.role == "user")
            .order_by(ChatMessage.id.desc()).limit(SAID)
        )).scalars())[::-1]  # fmt: skip
    now = str(getattr(ctx, "query", "") or "").strip()
    if now and (not rows or rows[-1].strip() != now):
        rows.append(now)  # this turn's message may not be stored yet
    return [r.strip()[:SAID_CHARS] for r in rows if (r or "").strip()][-SAID:]


async def _drafted(ctx, request: str, current: dict | None) -> dict:
    """{"body", "summary", "needs"} for what the user asked, by the builder the Workflows page uses."""
    from app.cache import rate_limited
    from app.workflows import drafting

    if await rate_limited(f"wf-draft:{ctx.user.id}", drafting.PER_HOUR, 3600):
        raise service.WorkflowError("That's a lot of drafts in an hour. Try again a little later.")
    try:
        return await drafting.draft(ctx.db, ctx.user, request, current, said=await _said(ctx))
    except drafting.DraftError as exc:
        raise service.WorkflowError(str(exc)) from exc


def _changed(row: Workflow, body: dict) -> dict:
    """What a redraft of a saved workflow changed. Options chat doesn't show the drafter stay as they are."""
    out = {k: body[k] for k in ("name", "description", "mode", "steps", "trigger") if body.get(k) and body[k] != getattr(row, k)}
    if (body.get("merge") or {}) != (row.merge or {}) and body["mode"] in service.LEAD_MODES:
        out["merge"] = body.get("merge") or {}
    had, options = row.options or {}, {}
    for key, value in _options(body.get("options")).items():
        old = had.get(key)
        if key == "deliver":
            if any((old or {}).get(k) != v and (v or (old or {}).get(k)) for k, v in value.items() if old or k != "on"):
                options[key] = value  # only what chat may set: saved addresses are kept by clean_deliver
        elif bool(value) != bool(old):
            options[key] = value
    if options:
        out["options"] = options
    return out


async def request_create(ctx, template: str = "", name: str = "", mode: str = "", steps: list | None = None, merge: dict | None = None,
                         trigger: dict | None = None, options: dict | None = None, description: str = "", request: str = "") -> dict:  # fmt: skip
    blocked = _blocked(ctx)
    if blocked:
        return {"error": blocked}
    try:
        agents = await _agents(ctx)
        body: dict = service.template_body(template) if template else {"mode": "sequential", "trigger": {"type": "manual"}}
        built: dict = {}
        if request.strip():
            built = await _drafted(ctx, request, body if template else None)
            body = {**body, **built["body"]}
        if name:
            body["name"] = name
        if description:
            body["description"] = description
        if mode:
            body["mode"] = mode
        if steps is not None:
            cat = await plugins.catalog(ctx.db, ctx.user)
            body["steps"] = [_step(s, agents, cat) for s in steps]
        if merge is not None:
            body["merge"] = _step(merge, agents)
        if trigger is not None:
            body["trigger"] = trigger
        if options is not None:
            body["options"] = {**(body.get("options") or {}), **_options(options)}
        cleaned = service.clean_workflow(body)
        await service.check_agents(ctx.db, ctx.user, cleaned)
        row, _ = await service.create(ctx.db, ctx.user, cleaned, template_key=template or "", proposed=True)
    except service.WorkflowError as exc:
        return {"error": str(exc)}
    out = {**_proposal_card(ctx, row, agents), **{k: built[k] for k in ("summary", "needs") if built.get(k)}}
    out["note"] += (" If they also asked how something works or connects, answer that first, step by step, from summary and needs. "
                    "Say what is still to connect and where.")  # fmt: skip
    return out


async def request_update(ctx, workflow: str, name: str = "", mode: str = "", steps: list | None = None, merge: dict | None = None,
                         trigger: dict | None = None, options: dict | None = None, enabled: bool | None = None,
                         description: str | None = None, request: str = "") -> dict:  # fmt: skip
    blocked = _blocked(ctx)
    if blocked:
        return {"error": blocked}
    try:
        row = await _find(ctx, workflow)
        agents = await _agents(ctx)
        changes: dict = {}
        if request.strip():
            now = {k: getattr(row, k) for k in ("name", "description", "mode", "steps", "merge", "trigger", "options")}
            changes = _changed(row, (await _drafted(ctx, request, now))["body"])
        if name:
            changes["name"] = name
        if description is not None:
            changes["description"] = description
        if mode:
            changes["mode"] = mode
        if steps is not None:
            cat = await plugins.catalog(ctx.db, ctx.user)
            changes["steps"] = [_step(s, agents, cat) for s in steps]
        if merge is not None:
            changes["merge"] = _step(merge, agents)
        if trigger is not None:
            changes["trigger"] = trigger
        if options is not None:
            changes["options"] = _options(options)
        if enabled is not None:
            changes["enabled"] = bool(enabled)
        if not changes:
            return {"error": "Nothing changed. Say in request what should be different."}
        if service.is_proposed(row):
            # Not saved yet: change the draft now and show a fresh card. Turning it on is the card's Save & enable.
            changes.pop("enabled", None)
            if changes:
                await service.check_agents(ctx.db, ctx.user, {"steps": changes.get("steps") or [], "merge": changes.get("merge") or {}, "_self": row.id})
                row, _ = await service.update(ctx.db, ctx.user, row, changes)
            return _proposal_card(ctx, row, agents, changed=bool(changes))
        service.clean_workflow(changes, partial=True, current=row)  # check now, so the card never shows something invalid
        await service.check_agents(ctx.db, ctx.user, {"steps": changes.get("steps") or [], "merge": changes.get("merge") or {}})
    except (LookupError, service.WorkflowError) as exc:
        return {"error": str(exc)}
    after = {
        "name": changes.get("name", row.name), "description": changes.get("description", row.description), "mode": changes.get("mode", row.mode),
        "steps": changes.get("steps", row.steps), "merge": changes.get("merge", row.merge),
        "trigger": service.clean_trigger(changes["trigger"]) if "trigger" in changes else row.trigger,
        "options": {**(row.options or {}), **(changes.get("options") or {})},
    }  # fmt: skip
    preview = _picture(ctx, "workflow_change", row, after, agents)
    if "enabled" in changes:
        preview["enabled"] = changes["enabled"]
        preview["text"] += f"\nTurned {'on' if changes['enabled'] else 'off'}"
    return _card(ctx, UPDATE, {"id": str(row.id), "changes": changes}, f"Change workflow: {row.name}", preview)


async def run_confirmed(ctx, tool: str, args: dict) -> dict:
    """Save a workflow the user confirmed on its card."""
    try:
        if tool == ENABLE:
            row = await service.get_owned(ctx.db, ctx.user, uuid.UUID(str(args.get("id"))))
            row, _secret = await service.enable_proposal(ctx.db, ctx.user, row)
            out = {"ok": True, "enabled": True, "saved": row.name, "id": str(row.id), "trigger": service.schedule_label(row.trigger or {}), "link": link(row.id)}
            if (row.trigger or {}).get("type") == "webhook":
                out["note"] = "The webhook address and its secret are shown on the workflow's page (Make a new secret)."
            return out
        if tool == CREATE:  # cards made before proposals (still valid until they expire)
            row, _secret = await service.create(ctx.db, ctx.user, dict(args.get("body") or {}), template_key=str(args.get("template") or ""))
            out = {"ok": True, "created": row.name, "id": str(row.id), "trigger": service.schedule_label(row.trigger or {}), "link": link(row.id)}
            if (row.trigger or {}).get("type") == "webhook":
                out["note"] = "The webhook address and its secret are shown on the workflow's page (Make a new secret)."
            return out
        if tool == UPDATE:
            row = await service.get_owned(ctx.db, ctx.user, uuid.UUID(str(args.get("id"))))
            row, _secret = await service.update(ctx.db, ctx.user, row, dict(args.get("changes") or {}))
            return {"ok": True, "updated": row.name, "trigger": service.schedule_label(row.trigger or {}), "enabled": row.enabled, "link": link(row.id)}
    except (LookupError, ValueError, service.WorkflowError) as exc:
        return {"error": str(exc)}
    return {"error": f"unknown workflow action {tool}"}
