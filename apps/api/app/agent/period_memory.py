"""Exact, scope-bound reuse of a validated period calculation, never its results."""

import json
import re
import uuid

from app.agent import arg_repair, connector_plan as cp, coverage, periods, read_binding


def window(text, today):
    match = periods.calendar_window(text, today)
    if not match:
        return None
    first, last, unit, (a, b) = match
    masked = text[:a] + " " * (b - a) + text[b:]
    if re.search(
        r"\b(?:19|20)\d{2}\b|\b(?:today|yesterday|since|until|prior|ago)\b", masked, re.I
    ) or read_binding.RELATIVE.search(masked):
        return None
    return first, last, unit, masked


def candidate(ctx, plan, out):
    from app.agent import deep, semantic_plans

    state = ctx.routing["semantic"]
    today = read_binding.local_day(ctx)
    dates = window(state["text"], today)
    if not dates or dates[:3] != (plan.start, plan.end, plan.interval) or len(out["series"]) != 1:
        return None
    state["info"]["period_status"] = "checking source"
    summary = isinstance(plan, periods.SummaryPlan)
    spec = plan if summary else plan.sources[0]
    record = next(r for r in ctx.results if r["result_id"] == spec.result_id)
    slug = record["connector_slug"]
    name = deep._action_of(record["tool_name"], record["args"])
    fields = arg_repair.inner(record["tool_name"], record["args"])[1].copy()
    step = [slug, name, sorted(fields)]
    if (
        not semantic_plans.allowed(ctx, step)
        or not deep._is_user_mcp(ctx.connectors[slug])
        or step not in state["seen"]
    ):
        return None
    state["info"]["period_status"] = "date mapping"
    keys = []
    for bound in dates[:2]:
        found = [k for k, v in fields.items() if v == str(bound)]
        if len(found) != 1:
            return None
        keys.append(found[0])
        del fields[found[0]]
    state["info"]["period_status"] = "filter mapping"
    empty = {k: "null" if v is None else "blank" for k, v in fields.items() if v is None or v == ""}
    fields = {k: v for k, v in fields.items() if k not in empty}
    slots = read_binding.bind(dates[3], fields, today) if fields else {}
    if slots is None:
        return None
    state["info"]["period_status"] = "measure mapping"
    schema = spec.model_dump(include={"metrics", "path", "dimensions", "date_field"})
    if summary:
        schema["metrics"] = [m.removeprefix("$.") for m in schema["metrics"]]
    if any(
        not re.fullmatch(r"[\w.-]{1,180}", key) for v in schema.values() for key in (v if isinstance(v, list) else [v])
    ):
        return None
    state["info"]["period_status"] = "validated"
    return dict(
        empty=empty,
        step=step,
        keys=keys,
        slots=slots,
        summary=summary,
        schema=schema,
        report=bool(plan.report_title),
        style=ctx.routing.get("period_style"),
    )


def capture(ctx, plan, out):
    state = ctx.routing.get("semantic")
    if not state:
        return
    try:
        state["period_count"] = state.get("period_count", 0) + 1
        state["period"] = candidate(ctx, plan, out) if state["period_count"] == 1 else None
    except (ValueError, KeyError, TypeError, AttributeError, StopIteration):
        state["period"] = None


async def run(ctx):
    from app.agent import deep, read_context, semantic_plans
    from app.desktop.client import prefer_local
    from langchain_core.messages import AIMessage, ToolMessage

    state = ctx.routing.get("semantic")
    if not state or state.get("selected") != state["field"] or prefer_local():
        return []
    recipe = state["plans"][state["field"]].get("period")
    state["info"]["period_status"] = "no verified calculation" if not recipe else "checking scope"
    if not recipe or recipe.get("style") != ctx.routing.get("period_style"):
        return []
    try:
        await cp.refresh(ctx)
        if not read_context.eligible(ctx) or not semantic_plans.allowed(ctx, recipe["step"]):
            return []
        slug, name, fields = recipe["step"]
        if recipe["step"] not in state["plans"][state["field"]]["steps"] or not deep._is_user_mcp(ctx.connectors[slug]):
            return []
        today = read_binding.local_day(ctx)
        dates = window(state["text"], today)
        if not dates or cp.digest(state["text"]) != state["field"]:
            return []
        first, last, unit, masked = dates
        args = {k: read_binding.convert(masked[a:b], kind, today) for k, (a, b, kind) in recipe["slots"].items()}
        if args and read_binding.bind(masked, args, today) != recipe["slots"]:
            return []
        for k, kind in recipe.get("empty", {}).items():
            args[k] = None if kind == "null" else ""
        start_key, end_key = recipe["keys"]
        args.update({start_key: str(first), end_key: str(last)})
        if sorted(args) != fields:
            return []
        state["info"]["period_status"] = "source revalidation"
        before = len(ctx.results)
        rev = cp.revision(ctx.connectors[slug])
        token = periods.EXPECTED_READ.set((slug, name, rev))
        try:
            await deep.call_user_tool(ctx, slug, name, args)
        finally:
            periods.EXPECTED_READ.reset(token)
        if len(ctx.results) != before + 1 or ctx.pending or ctx.injections or coverage.unresolved(ctx):
            return []
        record = ctx.results[-1]
        if (
            record.get("period_revision") != rev
            or record["connector_slug"] != slug
            or deep._action_of(record["tool_name"], record["args"]) != name
            or arg_repair.inner(record["tool_name"], record["args"])[1] != args
        ):
            return []
        state["info"]["period_status"] = "reconciling"
        label = f"{name} ({first} – {last})"
        spec = dict(recipe["schema"], result_id=record["result_id"], label=label[:100])
        params = dict(
            start=str(first), end=str(last), interval=unit, report_title=label[:120] if recipe["report"] else None
        )
        if recipe["summary"]:
            tool = periods.summary_tool(ctx)
            params.update(spec, start_key=start_key, end_key=end_key)
        else:
            tool = periods.tool(ctx)
            params["sources"] = [spec]
        response = await tool.ainvoke(params)
        if not response.get("series") or coverage.unresolved(ctx):
            state["info"]["invalidated"] = True
            return []
        state["info"].pop("period_status", None)
        state["info"]["period_reused"] = True
        call_id = "period_" + uuid.uuid4().hex[:12]
        return [
            AIMessage(content="", tool_calls=[dict(name=tool.name, id=call_id, args=params)]),
            ToolMessage(
                content=json.dumps(dict(response, filters=args), default=str), tool_call_id=call_id, name=tool.name
            ),
        ]
    except Exception:
        state["info"]["invalidated"] = True
        return []


def interval_redirect(ctx, slug, tool, args):
    """Ask for the full-range control before accepting individual bucket reads.

    Only gate the first attempt per bucket on bounded, explicit calendar windows.
    A retry remains available for connectors with a strict range limit.
    """
    from app.agent import deep, multiplan

    if (
        not ctx.routing.get("period_request")
        or ctx.routing.get("period_expanded")
        or ctx.pending
        or ctx.injections
        or not isinstance(args, dict)
    ):
        return None
    state = ctx.routing.get("semantic") or {}
    dates = window(state.get("text") or ctx.query, read_binding.local_day(ctx))
    if not dates or not multiplan.read_name(deep._action_of(tool, args)):
        return None
    first, last, unit, _ = dates
    _, fields, _ = arg_repair.inner(tool, args)
    keys = sorted((v, k) for k, v in fields.items() if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v))
    if len(keys) != 2 or keys[0][0] == keys[1][0]:
        return None
    (a, ka), (b, kb) = keys
    starts = []
    d = first
    while d <= last and len(starts) <= 16:
        if periods.bucket(d, unit) == d:
            starts.append(d)
        d += periods.DAY
    if not 2 <= len(starts) <= 16 or (a, b) not in {
        (str(x), str(y - periods.DAY)) for x, y in zip(starts, starts[1:] + [last + periods.DAY])
    }:
        return None
    ids = ctx.routing.setdefault("period_guided", set())
    identity = cp.digest([slug, tool, args])
    if identity in ids:
        return None
    ids.add(identity)
    return {
        "not_run": True,
        "full_range": {ka: str(first), kb: str(last)},
        "next": "Get a single full-range total first with the same filters. Use its result_id with summarize_periods to retrieve and reconcile every interval. If this source cannot read that range, retry the individual reads.",
    }
