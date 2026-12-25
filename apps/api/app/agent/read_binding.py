"""Bind explicit literal parameters without storing values or replaying model arguments."""

import json
import re
import uuid
from datetime import datetime, timedelta

from app.agent import connector_plan as cp

DATES = (
    ("%Y-%m-%d", r"\d{4}-\d\d-\d\d"),
    ("%d %B %Y", r"\d{1,2} [A-Za-z]+ \d{4}"),
    ("%B %d, %Y", r"[A-Za-z]+ \d{1,2}, \d{4}"),
)
RELATIVE = re.compile(
    r"\b(tomorrow|now|current|last|next|latest|previous|same|again|instead|above|those|these|that|them|it|earlier)\b",
    re.I,
)


def local_day(ctx):
    from app.agent.deep import _now

    return _now(getattr(ctx.user, "timezone", None) or "Asia/Kolkata").date()


def convert(raw, kind, today=None):
    if kind == "day" and today and raw.lower() in {"today", "yesterday"}:
        return (today - timedelta(days=int(raw.lower() == "yesterday"))).isoformat()
    if kind in ("literal", "upper", "lower", "capitalize", "title"):
        if not re.fullmatch(r"[\w.-]{1,80}", raw):
            raise ValueError
        return raw if kind == "literal" else getattr(raw, kind)()
    if kind == "int" and re.fullmatch(r"\d{1,12}", raw):
        return int(raw)
    if kind in dict(DATES):
        return datetime.strptime(raw, kind).date().isoformat()
    raise ValueError


def bind(text, args, today=None):
    if not args or RELATIVE.search(text) or len(args) > 12:
        return None
    slots = {}
    for key, value in args.items():
        if (
            type(value) not in (str, int)
            or not str(value)
            or re.search("secret|password|token|auth|key|credential", key, re.I)
        ):
            return None
        date = isinstance(value, str) and re.fullmatch(DATES[0][1], value)
        specs = (
            DATES + (("day", "today|yesterday"),)
            if date
            else [
                (k, re.escape(str(value)))
                for k in (("int",) if type(value) == int else ("literal", "upper", "lower", "capitalize", "title"))
            ]
        )
        matches = {}
        for kind, pattern in specs:
            for m in re.finditer(r"(?<!\w)(?:" + pattern + r")(?!\w)", text, re.I):
                try:
                    if convert(m[0], kind, today) == value:
                        matches.setdefault(m.span(), kind)
                except ValueError:
                    continue
        if len(matches) != 1:
            return None
        (start, end), kind = next(iter(matches.items()))
        slots[key] = [start, end, kind]
    return slots


def resolve(state, today=None):
    if state.get("selected") != state["field"] or cp.digest(state["text"]) != state["field"]:
        return None
    row = state["plans"][state["field"]]
    slots = row.get("slots")
    if not slots or len(row["steps"]) != 1:
        return None
    slug, name, fields = row["steps"][0]
    if sorted(slots) != fields:
        return None
    args = {key: convert(state["text"][start:end], kind, today) for key, (start, end, kind) in slots.items()}
    return (slug, name, args) if bind(state["text"], args, today) == slots else None


async def run(ctx):
    from app.agent import deep, read_context
    from app.desktop.client import prefer_local
    from langchain_core.messages import AIMessage, ToolMessage

    try:
        state = ctx.routing["semantic"]
        if not read_context.eligible(ctx) or prefer_local() or ctx.job and getattr(ctx.job, "checkpoint", None):
            return []
        from app.agent.analytics_view import exact_read
        bound = exact_read(ctx) if getattr(ctx.routing.get("analysis"), "operation", "") == "group" else resolve(state, local_day(ctx))
        if not bound:
            return []
        slug, name, args = bound
        await cp.refresh(ctx)
        if not read_context.eligible(ctx) or not deep._is_user_mcp(ctx.connectors[slug]):
            return []
        ctx.routing["binding_read"] = True
        try:
            result = await deep.call_user_tool(ctx, slug, name, args)
        finally:
            ctx.routing.pop("binding_read", None)
        call_id = "read_" + uuid.uuid4().hex[:12]
        call = AIMessage(
            content="",
            tool_calls=[dict(name="call_tool", id=call_id, args=dict(connector_slug=slug, tool_name=name, args=args))],
        )
        # observe() validates the raw response and coverage before a model preview is built.
        # The preview may be marked partial even though the authorized original is complete.
        from app.agent.semantic_plans import completed_reads

        if not completed_reads(ctx):
            state["expanded"] = True
        else:
            state["info"]["direct_read"] = True
        return [call, ToolMessage(content=json.dumps(result, default=str), tool_call_id=call_id, name="call_tool")]
    except Exception:
        ctx.routing.get("semantic", {})["expanded"] = True
        return []
