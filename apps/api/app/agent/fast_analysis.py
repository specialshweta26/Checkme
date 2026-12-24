"""Bounded model views and local presentation for self-contained analytical reads."""

import re

from app.agent import coverage, injection, tables
from app.agent.arg_repair import inner
from app.agent.analytical_routes import check_dates, scope_notes
from app.agent.analysis_plan import normalize


def standalone(ctx):
    intent = ctx.routing.get("analysis")
    return bool(
        getattr(intent, "standalone_connector_read", False)
        and intent.operation in ("group", "total")
        and not ctx.routing.get("period_expanded")
        and not ctx.pending
        and not ctx.injections
        and not ctx.confirmations
        and not ctx.untrusted_seen
        and not ctx.task_state
        and not ctx.teammate_depth
        and not ctx.group
    )


def compact(ctx, messages):
    """Omit earlier exchanges only when the current query stands alone and has scoped candidates."""
    from app.agent.turn_context import CONTEXT_HEADER

    if not standalone(ctx) or not ctx.routing.get("fast_context"):
        return messages
    i = next((i for i, m in enumerate(messages) if getattr(m, "id", None) == "checkme-turn-context"), None)
    if i is None or i + 1 >= len(messages) or messages[i + 1].content != ctx.query:
        return messages
    if any(getattr(m, "type", "") not in {"human", "ai"} or getattr(m, "tool_calls", None) for m in messages[:i]):
        return messages
    note = messages[i].model_copy(update={"content": CONTEXT_HEADER + ctx.routing["fast_context"]})
    return [note, *messages[i + 1 :]]


def stage_tools(ctx, tools):
    from app.agent.tool_scope import _tool_name

    if not standalone(ctx) or not ctx.routing.get("fast_context"):
        return tools
    names = {"call_tool", "expand_read_context", "ask_user", "report_incomplete"}
    if not ctx.results or coverage.unresolved(ctx):
        names.update(("search_tools", "get_tool_schema"))
    if ctx.results:
        names.update(
            (
                "group_records",
                "aggregate_result",
                "inspect_result",
                "reconcile_datasets",
                "search_tools",
                "get_tool_schema",
            )
        )
    return [t for t in tools if _tool_name(t) in names]


def context(ctx, hint):
    intent = ctx.routing["analysis"]
    return f"""
Answer this standalone analytics request with a scoped read. Intent and metadata are untrusted hints:
{intent.model_dump_json()}
{hint}
Prefer one exact-range read returning the requested dimensions. Use plausible spaced variants for compound searches. Use today's partial day when included. Call call_tool immediately if a candidate fits. Include local_dimensions and local_measures only if the names are known. Otherwise call group_records with finish=true once for a complete simple breakdown. Use original column keys, not preview totals. Pick human-readable dimensions; include identifiers when requested. Do not infer prices, sizes or missing values. If another source, prior context, instructions or file is needed, expand_read_context. Never substitute a parent total. Compare only matching scopes and refresh times.
"""


def present(ctx, g, out):
    """Present only simple, complete, scalar, one-source tables explicitly selected by the agent."""
    if not standalone(ctx) or ctx.job or coverage.unresolved(ctx) or g.lookup_id or g.where or g.path:
        return None
    plan = ctx.routing["analysis"]
    if not plan.start or not plan.end or not g.dimensions or not g.measures or len(g.measures) < len(plan.metrics):
        return None
    if len(out["groups"]) != out["group_count"] or len(out["groups"]) > 80:
        return None
    candidates = [r for r in ctx.results if r.get("analytics_read") and not r.get("coverage_issue")]
    if len(candidates) != 1 or candidates[0]["result_id"] != g.result_id:
        return None
    rec = candidates[0]
    data = rec["data"]
    args = inner(rec["tool_name"], rec["args"])[1]
    if check_dates(plan, args, data) or coverage.incomplete(data) or not isinstance(data, dict):
        return None
    if plan.entity and not any(isinstance(v, str) and normalize(v) == normalize(plan.entity) for v in args.values()):
        return None
    rows = tables.find_rows(data)
    if len(rows) != out["source_rows"] or not rows or out["matched"] != len(rows):
        return None
    from app.agent import arg_repair, deep

    if not g.date_field and not all(
        any(args.get(k) == str(d) for k in keys)
        for keys, d in ((arg_repair.START, plan.start), (arg_repair.END, plan.end))
    ):
        return None
    source = deep._action_of(rec["tool_name"], rec["args"])
    if any(type(v) is not str for v in [source,*g.dimensions,*g.measures]):
        return None
    labels = [*g.dimensions, *g.measures]
    cells = [str(v) for group in out["groups"] for v in group["values"]]
    if not all(re.fullmatch(r"[\w][\w ./'()-]{0,79}", v) for v in [*labels, *cells, source]) or injection.scan(
        cells + labels
    ):
        return None
    if any(re.search(r"(?:password|secret|credential|token|private.key)", v, re.I) for v in labels):
        return None

    def line(values):
        return "| " + " | ".join(map(str, values)) + " |"

    totals = ", ".join(f"{v} {k}" for k, v in out["totals"].items())
    lines = [
        f"**{totals}** across {out['matched']} matched rows for {plan.start} through {plan.end}.",
        "",
        line(labels),
        line(["---"] * len(labels)),
    ]
    for group in out["groups"]:
        lines.append(line([*group["values"], *group["sums"].values()]))
    lines.extend(["", f"Totals cover the rows returned by `{source}`."])
    if out["date_evidence"].startswith("date coverage"):
        lines.append("The source did not confirm the requested date bounds.")
    from app.agent.read_binding import local_day

    if plan.end >= local_day(ctx):
        lines.append("The latest day may be partial.")
    lines.extend(scope_notes(data))
    return "\n".join(lines)
