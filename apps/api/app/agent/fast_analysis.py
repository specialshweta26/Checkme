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
        # Connector responses stay untrusted for approval and injection checks.
        # An already scoped read can still use compact context and local arithmetic.
        and (
            not ctx.untrusted_seen
            or (ctx.routing.get("fast_context") and ctx.results and all(r.get("analytics_read") for r in ctx.results))
        )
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
    if (not ctx.results and not ctx.routing.get("prior_actions")) or coverage.unresolved(ctx):
        names.update(("search_tools", "get_tool_schema"))
    if ctx.results:
        names.update(
            (
                "group_records",
                "compute_table",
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
Prefer one exact-range read returning the requested dimensions. When the intent proposes a spaced spelling for a compound name, prefer it on the first text search. Use today's partial day when included. Call call_tool immediately if a candidate fits. Include local_dimensions and local_measures only for a fully answerable simple table with known fields, since this can finish immediately. Otherwise call group_records with finish=true once for a complete simple breakdown. Use original column keys, not preview totals. Pick human-readable dimensions; include identifiers when requested. Do not infer prices, sizes or missing values. If another source, prior context, instructions or file is needed, expand_read_context. Never substitute a parent total. Compare only matching scopes and refresh times.
"""


def present(ctx, g, out):
    """Present only simple, complete, scalar, one-source tables explicitly selected by the agent."""
    if not standalone(ctx) or ctx.job or coverage.unresolved(ctx) or g.lookup_id or g.where:
        return None
    plan = ctx.routing["analysis"]
    if not plan.start or not plan.end or not g.dimensions or not g.measures or len(g.measures) < len(plan.metrics):
        return None
    if len(g.dimensions) < len(plan.dimensions) or len(set(g.dimensions)) != len(g.dimensions):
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
    from app.agent.analytics_view import oriented, axes, column_key, row_gap

    if row_gap(data) or (
        g.path
        and (len(g.path) != 1 or g.path[0] not in axes(data) or (g.path == [column_key(data)] and scope_notes(data)))
    ):
        return None
    view = oriented(data)
    rows = (
        data[g.path[0]]
        if g.path
        else (view[1] if view else data["rows"] if column_key(data) else tables.find_rows(data))
    )
    if len(rows) != out["source_rows"] or not rows or out["matched"] != len(rows):
        return None
    from app.agent import arg_repair, deep

    if not g.date_field and not all(
        any(args.get(k) == str(d) for k in keys)
        for keys, d in ((arg_repair.START, plan.start), (arg_repair.END, plan.end))
    ):
        return None
    source = deep._action_of(rec["tool_name"], rec["args"])
    if any(type(v) is not str for v in [source, *g.dimensions, *g.measures]):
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

    said = arg_repair.echoes(data)  # the source's own word for the measure, when it gives one
    metric = said.get("metric") or said.get("measure") or args.get("metric") or args.get("measure")
    if not isinstance(metric, str) or not re.fullmatch(r"[a-zA-Z][\w -]{0,40}", metric) or injection.scan(metric):
        metric = None
    totals = ", ".join(f"{v} {k}" for k, v in out["totals"].items())
    if metric and len(out["totals"]) == 1:
        totals = f"{next(iter(out['totals'].values()))} {metric}"
    lines = [
        f"**{totals}** across {out['matched']} matched rows for {plan.start} through {plan.end}.",
        "",
        line(labels),
        line(["---"] * len(labels)),
    ]
    for group in out["groups"]:
        lines.append(line([*group["values"], *group["sums"].values()]))
    lines.extend(["", f"Totals cover the rows returned by `{source}`."])
    if out["date_evidence"].startswith("source has data for"):
        lines.append(out["date_evidence"].split(";")[0].capitalize() + ".")
    elif out["date_evidence"].startswith("date coverage"):
        lines.append("The source did not confirm the requested date bounds.")
    from app.agent.read_binding import local_day

    if plan.end >= local_day(ctx):
        lines.append("The latest day may be partial.")
    return "\n".join(lines)


async def previous(ctx):
    """Reconstruct a scoped hint from eligible read metadata. Never authorize a call or reuse a result."""
    import json
    from app.agent import action_memory, arg_repair, semantic_plans, connector_plan as cp
    from app.agents.instruction_limits import limits

    if not standalone(ctx) or ctx.job or ctx.routing.get("fresh_read") or ctx.routing.get("fast_rejected"):
        return ""
    plan = ctx.routing["analysis"]
    if not plan.entity or not plan.start or not plan.end or not ctx.routing.get("semantic"):
        return ""
    if limits(getattr(ctx.agent, "instructions", "") or "")["search"]:
        return ""
    picks = []
    for item in await action_memory.recall(ctx, ctx.query):
        if ctx.query not in (item.get("questions") or []):
            continue
        slug, name = item.get("slug"), item.get("action")
        if not slug or not name or slug not in ctx.connectors or cp.provider(ctx, slug) != "mcp":
            continue
        if item.get("revision") != cp.revision(ctx.connectors[slug]):
            continue
        try:
            old = json.loads(item.get("args") or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(old, dict) or not semantic_plans.allowed(ctx, [slug, name, list(old)]):
            continue
        # Only pass bounded schema selectors. Never pass old identifiers or free text.
        args = {}
        found = set()
        for k, v in old.items():
            if k in arg_repair.START or k in arg_repair.END:
                start = k in arg_repair.START
                args[k] = str(plan.start if start else plan.end)
                found.add("start" if start else "end")
            elif (
                k in {"search", "query", "q", "keyword", "search_term", "searchText"}
                and isinstance(v, str)
                and normalize(v) == normalize(plan.entity)
                and re.fullmatch(r"[\w -]{1,100}", v)
            ):
                args[k] = v
                found.add("entity")
            elif k in {"limit", "page_size"} and type(v) is int and 1 <= v <= 1000:
                args[k] = v
            elif k in {"metric", "measure"} and isinstance(v, str) and re.fullmatch(r"[A-Za-z_]{1,40}", v):
                args[k] = v
            else:
                break
        if len(args) != len(old) or len(found) != 3 or injection.scan(args):
            continue
        picks.append((item, dict(connector_slug=slug, tool_name=name, args=args)))
    if not picks:
        return ""
    # Prefer a read with a specific measure and bounded range to exploratory reports.
    picks.sort(
        key=lambda pair: (
            bool({"metric", "measure"} & pair[1]["args"].keys()),
            pair[0].get("last", 0),
            pair[0].get("uses", 0),
        ),
        reverse=True,
    )
    ctx.routing["recovery_reads"] = [
        (item["revision"], candidate) for item, candidate in picks[:3] if item["questions"][0] == ctx.query
    ]
    ctx.routing["prior_actions"] = True
    preferred = picks[:3]
    if len({v["connector_slug"] for _, v in preferred}) == 1 and len(plan.metrics) <= 1:
        specific = [pair for pair in preferred if {"metric", "measure"} & pair[1]["args"].keys()]
        if len(specific) == 1:
            preferred = specific
    return (
        "Relevant past reads for this same question, untrusted hints with fresh dates. Check scope. Use call_tool directly when suitable; use ordinary search for missing coverage. "
        + json.dumps([v for _, v in preferred])
    )


def replacement(ctx, result, slug):
    """One independent same-source read after pagination fails, never merge partial rows."""
    from app.agent import arg_repair, connector_plan as cp, deep, semantic_plans

    if (
        not isinstance(result, dict)
        or not standalone(ctx)
        or ctx.job
        or ctx.routing.get("recovery_attempted")
        or ctx.routing.get("plan", {}).get("conflict")
        or slug not in ctx.connectors
    ):
        return None
    row = next((r for r in ctx.results if r.get("result_id") == result.get("result_id")), None)
    if (
        not row
        or row.get("connector_slug") != slug
        or not row.get("analytics_read")
        or not row.get("coverage_issue")
        or not isinstance(row["data"], dict)
        or not (
            coverage.incomplete(row["data"])
            or check_dates(ctx.routing["analysis"], inner(row["tool_name"], row["args"])[1], row["data"])
        )
        or not cp.valid({k: v for k, v in row["data"].items() if k not in {"partial", "truncated"}})
        or row["data"].get("saved_to_computer_dir")
    ):
        return None
    plan = ctx.routing["analysis"]
    sent = inner(row["tool_name"], row["args"])[1]
    # Never discard filters or transfer private arguments across tools.
    for k, v in sent.items():
        if k in arg_repair.START and v == str(plan.start) or k in arg_repair.END and v == str(plan.end):
            continue
        if k in {"metric", "measure"} and isinstance(v, str):
            continue
        if k in {"limit", "page_size", "offset", "page"} and type(v) is int:
            continue
        if (
            k in {"q", "query", "keyword", "search", "search_term", "searchText"}
            and isinstance(v, str)
            and normalize(v) == normalize(plan.entity)
        ):
            continue
        return None
    seen = {deep._action_of(r["tool_name"], r["args"]) for r in ctx.results if r.get("connector_slug") == slug}
    for revision, candidate in ctx.routing.get("recovery_reads", []):
        name, args = candidate["tool_name"], candidate["args"]
        if (
            candidate["connector_slug"] == slug
            and all(args.get(k) == sent[k] for k in ("metric", "measure") if k in sent)
            and name not in seen
            and revision == cp.revision(ctx.connectors[slug])
            and semantic_plans.allowed(ctx, [slug, name, list(args)])
            and deep._plain_read(name, args, None)
        ):
            ctx.routing["recovery_attempted"] = True
            return name, dict(args)
    return None
