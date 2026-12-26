"""Bounded time-series analytics over authorized results already held in this turn."""

import asyncio
import re
from contextvars import ContextVar
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, Field

from app.agent import coverage, connector_plan as cp, tables

DAY = timedelta(days=1)


class Series(BaseModel):
    result_id: str = Field(max_length=64)
    path: list[str] = Field(
        default_factory=list, max_length=10, description="Object keys to the daily rows. Empty selects the sole table."
    )
    date_field: str = Field(max_length=100, description="ISO calendar date column or array index")
    metrics: list[str] = Field(
        min_length=1,
        max_length=6,
        description="Additive numeric columns or indexes only, never rates, balances or cumulative totals.",
    )
    label: str = Field(min_length=1, max_length=100, description="Source and scope including units")
    dimensions: list[str] = Field(
        default_factory=list, max_length=4, description="Columns distinguishing disjoint rows within a day, if needed."
    )


class Trend(BaseModel):
    sources: list[Series] = Field(min_length=1, max_length=4)
    start: date
    end: date
    interval: Literal["day", "week", "month"]
    report_title: str | None = Field(
        default=None,
        max_length=120,
        description="Set to generate the downloadable HTML table and chart when a report is appropriate.",
    )


def calendar_window(text, today):
    """Explicit relative calendar windows only. Other wording is interpreted by the model."""
    matches = list(
        re.finditer(r"\b(?:past|last|previous)\s+(\d{1,3})\s+(?:completed?\s+)?(days?|weeks?|months?)\b", text, re.I)
    )
    match = matches[0] if len(matches) == 1 else None
    if (
        match
        and 1 <= int(match[1]) <= 104
        and not re.search(r"\b(rolling|through today|including|fiscal|so far)\b", text, re.I)
    ):
        count = int(match[1])
        unit = match[2].lower().rstrip("s")
        stop = today
        if unit == "week":
            stop -= timedelta(days=today.weekday())
            first = stop - timedelta(weeks=count)
        elif unit == "month":
            stop = today.replace(day=1)
            year, month = divmod(stop.year * 12 + stop.month - 1 - count, 12)
            first = date(year, month + 1, 1)
        else:
            if not re.search(r"\b(complete[d]?|full|yesterday|excluding|before|until|ending|through)\b", text, re.I):
                stop += DAY
            first = stop - count * DAY
        return first, stop - DAY, unit, match.span()
    return None


def hint(text, today):
    match = calendar_window(text, today)
    if re.search(r"\b(schedule|remind|publish|notify|send|book|delete|update|email|calendar)\b", text, re.I):
        return ""
    if not match and not re.search(
        r"\b(trends?|week(?:ly| over week)|month(?:ly| over month)|time series|day by day)\b", text, re.I
    ):
        return ""
    window = ""
    if match:
        first, last, unit, _ = match
        basis = (
            "Calendar days including today (today may be partial)"
            if unit == "day" and last == today
            else f"Complete calendar {unit} periods"
        )
        window = f"{basis} {first} through {last} inclusive. State this basis. Explicit user constraints override. "
    return (
        window
        + """When a verified period calculation is already supplied, answer directly from it without repeating discovery or creating another report. If no applicable catalog results are supplied, use one search_tools call for a filtered date-range summary or dated daily table. Skip preliminary connector listing, todos and redundant schema inspection when parameters are known. Start with one full-range call per source using the exact calendar bounds. Never add weekly values in your head. Use the worker tools to check every total before answering. Use report_title for an HTML chart when requested or expected by the prior report format. Respect text-only requests. Confirm entity, grain, dates, units and filters. Use analyze_periods on stored result IDs for all buckets, changes, high/low and totals in one call. Use separate sources for non-equivalent definitions. Never sum overlapping scopes, percentages or snapshots. If a source returns range totals, call summarize_periods ONCE with the full-range result_id, its actual date parameters and additive metric paths. It retrieves the intervals, verifies totals and renders a report locally. Do not manually loop or use a computer for this. For weeks, months or a leader per period from a table's own rows, use compute_table once on its result_id. For a verified single series in a chat table emit [[period_table]] once instead of copying rows. The worker inserts exact values. Give the totals, units, scope and concise insights in prose. Prefer the same source as a previous comparable report. Keep conflicting figures separate. For report output set report_title to get the local HTML chart and table and cite download_url. Do not recreate the attachment. Use expand_read_context when other tools or earlier history are needed."""
    )


def rows_for(data, path):
    for key in path:
        if not isinstance(data, dict) or coverage.incomplete(data) or data.get("args_ignored"):
            raise ValueError("Incomplete table or ignored filters")
        data = data[key]
    if not path and isinstance(data, dict):
        candidates = []

        def visit(node, depth):
            if depth > 8:
                return
            if isinstance(node, list) and node and isinstance(node[0], (dict, list)):
                candidates.append(node)
            elif isinstance(node, dict):
                for child in node.values():
                    visit(child, depth + 1)

        visit(data, 0)
        if len(candidates) != 1:
            raise ValueError("Specify the path to exactly one daily table")
        data = candidates[0]
    if not isinstance(data, list) or not 1 <= len(data) <= 10000:
        raise ValueError("Need 1–10000 daily rows per table")
    return data


def bucket(day, interval):
    if interval == "week":
        return day - timedelta(days=day.weekday())
    if interval == "month":
        return day.replace(day=1)
    return day


def number(x):
    if isinstance(x, bool) or len(str(x)) > 48:
        raise ValueError("Missing or invalid measure")
    v = Decimal(str(x))
    if not v.is_finite() or abs(v) > 10**16 or v.as_tuple().exponent < -18:
        raise ValueError("Non-finite or unsupported precision")
    return v


def analyze(data, series, plan):
    from app.agent.jsonsize import fits

    if not cp.valid(data) or coverage.incomplete(data) or not fits(data, 4_000_000):
        raise ValueError("Incomplete or oversized source. Narrow the read or request complete pages.")
    if isinstance(data, dict) and (data.get("args_ignored") or data.get("saved_to_computer_dir")):
        raise ValueError("Source ignored filters or only a preview is available")
    fields = [series.date_field, *series.metrics, *series.dimensions]
    if len(set(fields)) != len(fields):
        raise ValueError("Expected distinct columns")
    span = (plan.end - plan.start).days + 1
    if not 1 <= span <= 1096:
        raise ValueError("Choose 1–1096 days")
    groups = {}
    seen = set()
    days = set()
    for row in rows_for(data, series.path):
        raw = tables._cell(row, series.date_field)
        if not isinstance(raw, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", raw):
            raise ValueError("Use ISO date rows in the requested timezone")
        d = date.fromisoformat(raw)
        if not plan.start <= d <= plan.end:
            raise ValueError("Date outside the requested range. Check the source filters.")
        dimensions = tuple(tables._cell(row, k) for k in series.dimensions)
        if None in dimensions or (d, dimensions) in seen:
            raise ValueError("Duplicate or missing grain. Select disjoint dimensions or a daily summary.")
        seen.add((d, dimensions))
        days.add(d)
        key = max(plan.start, bucket(d, plan.interval))
        values = groups.setdefault(key, [Decimal(0)] * len(series.metrics))
        for i, m in enumerate(series.metrics):
            values[i] += number(tables._cell(row, m))
    if len(days) != span:
        raise ValueError(f"Missing {span - len(days)} calendar days. Do not infer zero activity.")
    if len(groups) > 104:
        raise ValueError("At most 104 buckets. Use a larger interval.")
    return summarize(groups, series, plan, len(days))


def summarize(groups, series, plan, day_count):
    keys = sorted(groups)
    rows = []
    previous = None
    for i, k in enumerate(keys):
        end = keys[i + 1] - DAY if i + 1 < len(keys) else plan.end
        values = groups[k]
        changes = (
            [round(float((v - p) * 100 / abs(p)), 2) if p else None for v, p in zip(values, previous)]
            if previous
            else [None] * len(values)
        )
        rows.append([str(k), str(end), *map(float, values), *changes])
        previous = values
    stats = []
    for i, metric in enumerate(series.metrics):
        stats.append(
            dict(
                metric=metric,
                total=float(sum(v[i] for v in groups.values())),
                peak=str(max(keys, key=lambda k: groups[k][i])),
                low=str(min(keys, key=lambda k: groups[k][i])),
            )
        )
    return dict(
        title=series.label,
        columns=["Start", "End", *series.metrics, *[m + " change %" for m in series.metrics]],
        rows=rows,
        stats=stats,
        days=day_count,
    )


def tool(ctx):
    from langchain_core.tools import StructuredTool

    async def analyze_periods(**kwargs):

        plan = Trend.model_validate(kwargs)
        outputs = []
        sources = []
        try:
            for spec in plan.sources:
                record = next((r for r in ctx.results if r.get("result_id") == spec.result_id), None)
                if not record or record.get("coverage_issue") or not record.get("analytics_read"):
                    raise ValueError("Need a complete authorized read from this turn. Check result_id and coverage.")
                columns = (record.get("profile") or {}).get("columns") or {}
                if any(columns.get(metric, {}).get("summation") == "non-additive" for metric in spec.metrics):
                    raise ValueError("Cannot sum a non-additive measure. Use its additive components.")
                outputs.append(analyze(record["data"], spec, plan))
                sources.append(record["source_tool"])
        except (ValueError, KeyError, IndexError, TypeError, InvalidOperation) as exc:
            return {
                "error": str(exc)[:200],
                "next": "Inspect saved results for exact path and columns or expand for a complete source.",
            }
        return await publish(ctx, plan, outputs, sources, "analyze_periods")

    return StructuredTool.from_function(
        coroutine=analyze_periods,
        name="analyze_periods",
        args_schema=Trend,
        description="Compute day/week (Monday)/month trends, changes, totals and extremes across complete daily tables already read this turn. One row per day or disjoint dimension. Separate sources never combined. Use report_title for a worker-generated HTML chart and table.",
    )


async def publish(ctx, plan, outputs, sources, operation):
    from app.agent import deep, computer_harness, multiplan

    out = dict(interval=plan.interval, sources=sources, series=outputs)
    ctx.derived.append(dict(source_tool=operation, args=plan.model_dump(mode="json"), data=out.copy()))
    ctx.used_tools.append(operation)
    multiplan.trace(ctx)["periods"] = sum(len(t["rows"]) for t in outputs)
    if plan.report_title and not coverage.unresolved(ctx):
        slug = computer_harness.computer_slug(ctx)
        if slug and getattr(ctx.connectors[slug], "provider", "") == "daytona":
            charts = [
                dict(
                    type="line",
                    title=t["title"] + " — " + t["columns"][2],
                    labels=[r[0] for r in t["rows"]],
                    series=[dict(name=t["columns"][2], values=[r[2] for r in t["rows"]])],
                )
                for t in outputs
            ]
            report = await deep.call_user_tool(
                ctx,
                slug,
                "write_analytics_report",
                dict(
                    title=plan.report_title,
                    period=f"{plan.start} – {plan.end}",
                    source=", ".join(sources),
                    tables=outputs,
                    charts=charts,
                ),
            )
            if isinstance(report, dict):
                out["report"] = {k: report[k] for k in ("filename", "download_url", "error") if k in report}
    if ctx.routing.get("period_request"):
        from app.agent import period_memory

        period_memory.capture(ctx, plan, out)
    if len(outputs) == 1 and not coverage.unresolved(ctx) and ctx.routing.get("period_request"):
        out["presentation"] = (
            "For a table use [[period_table]] on its own line. The worker fills it with verified rows. State units and metric definitions in the prose. Do not transcribe rows."
        )
    return out


def render_table(ctx, text):
    if "[[period_table]]" not in text:
        return text
    series = [
        t
        for d in ctx.derived
        if d.get("source_tool") in ("summarize_periods", "analyze_periods")
        for t in d.get("data", {}).get("series", [])
    ]
    if len(series) != 1 or ctx.pending or ctx.injections or coverage.unresolved(ctx):
        return text.replace("[[period_table]]", "")
    table = series[0]

    def cell(value):
        if value is None:
            return "—"
        if isinstance(value, float):
            if value.is_integer():
                return str(int(value))
            # Trim floating point noise only within a few units of binary precision.
            import math

            for places in range(9):
                if abs(value - round(value, places)) <= 4 * math.ulp(value):
                    return f"{value:.{places}f}"
            return str(value)
        return re.sub(r"[^\w .%:›-]", "_", str(value))

    def line(values):
        return "| " + " | ".join(map(cell, values)) + " |"

    cols = [c.replace("_", " ").replace(".", " › ") for c in table["columns"]]
    lines = [line(cols), "| " + " | ".join(["---"] * len(cols)) + " |", *map(line, table["rows"])]
    return text.replace("[[period_table]]", "\n\n" + "\n".join(lines) + "\n\n", 1).replace("[[period_table]]", "")


EXPECTED_READ = ContextVar("period_expected_read", default=None)


class SummaryPlan(BaseModel):
    result_id: str = Field(max_length=64, description="Successful full-range summary from this turn")
    start: date
    end: date
    interval: Literal["day", "week", "month"]
    start_key: str = Field(max_length=100, description="Inclusive start argument name in the original read")
    end_key: str = Field(max_length=100, description="Inclusive end argument name")
    metrics: list[str] = Field(
        min_length=1,
        max_length=6,
        description="Dot paths to additive totals in original data, e.g. totals.amount. Never rates or cumulative metrics.",
    )
    label: str = Field(max_length=100)
    report_title: str | None = Field(default=None, max_length=120)


def measures(record, plan):
    data = record["data"]
    if (
        not record.get("analytics_read")
        or record.get("coverage_issue")
        or not cp.valid(data)
        or coverage.incomplete(data)
        or not isinstance(data, dict)
        or data.get("args_ignored")
    ):
        raise ValueError("Incomplete read or filters not applied")
    totals = []
    for path in plan.metrics:
        value = data
        if not 0 < len(path) <= 180:
            raise ValueError("Invalid metric path")
        for key in path.removeprefix("$.").split("."):
            if isinstance(value, list) and key.isdecimal() and int(key) < len(value):
                value = value[int(key)]
                continue
            if not isinstance(value, dict) or key not in value:
                raise ValueError("Provide original dot paths to scalar totals")
            value = value[key]
        totals.append(number(value))
    return totals


async def from_summary(ctx, plan):
    from app.agent import deep, arg_repair, multiplan

    record = next((r for r in ctx.results if r["result_id"] == plan.result_id), None)
    if not record or not plan.start < plan.end or (plan.end - plan.start).days > 730:
        raise ValueError("Need a full-range read for 2–731 days")
    await cp.refresh(ctx)
    reference = measures(record, plan)
    slug = record["connector_slug"]
    tool_name = record["tool_name"]
    args = record["args"]
    name = deep._action_of(tool_name, args)
    key, fields, as_text = arg_repair.inner(tool_name, args)
    if (
        not multiplan.read_name(name)
        or not cp.permitted(ctx, slug, name)
        or not deep._is_user_mcp(ctx.connectors[slug])
        or cp.revision(ctx.connectors[slug]) != record.get("period_revision")
        or not record.get("period_revision")
        or fields.get(plan.start_key) != str(plan.start)
        or fields.get(plan.end_key) != str(plan.end)
    ):
        raise ValueError("Need a verified read with matching inclusive ISO date bounds")

    def matches(r, scoped):
        return (
            r.get("connector_slug") == slug
            and r.get("tool_name") == tool_name
            and r.get("period_revision") == record["period_revision"]
            and deep._action_of(tool_name, r["args"]) == name
            and arg_repair.inner(tool_name, r["args"])[1] == scoped
        )

    groups = {}
    for n in range((plan.end - plan.start).days + 1):
        groups[max(plan.start, bucket(plan.start + n * DAY, plan.interval))] = None
    if not 2 <= len(groups) <= 16:
        raise ValueError("Use daily rows for more than 16 intervals")
    keys = list(groups)

    async def interval(first, stop):
        if ctx.pending or ctx.injections or cp.revision(ctx.connectors.get(slug)) != record["period_revision"]:
            raise ValueError("Read scope changed or batch paused")
        scoped = {**fields, plan.start_key: str(first), plan.end_key: str(stop - DAY)}
        previous = [measures(r, plan) for r in ctx.results if matches(r, scoped)]
        if previous:
            if any(row != previous[0] for row in previous):
                raise ValueError("Conflicting reads for the same period")
            groups[first] = previous[0]
            return
        if ctx.routing.get("period_calls", 0) >= 16:
            raise ValueError("Read limit reached. Use a daily table.")
        ctx.routing["period_calls"] = ctx.routing.get("period_calls", 0) + 1
        updated = arg_repair.wrap(args, key, scoped, as_text)
        pos = len(ctx.results)
        token = EXPECTED_READ.set((slug, name, record["period_revision"]))
        try:
            await deep.call_user_tool(ctx, slug, tool_name, updated)
        finally:
            EXPECTED_READ.reset(token)
        returned = [r for r in ctx.results[pos:] if matches(r, scoped)]
        if len(returned) != 1 or ctx.injections or ctx.pending:
            raise ValueError("Read changed or failed. Verify current scope.")
        groups[first] = measures(returned[0], plan)

    # Match the MCP per-connector concurrency ceiling. Drain each batch before
    # returning any error so late reads cannot mutate the next agent step.
    ranges = list(zip(keys, keys[1:] + [plan.end + DAY]))
    for offset in range(0, len(ranges), 4):
        outcomes = await asyncio.gather(
            *(interval(a, b) for a, b in ranges[offset : offset + 4]), return_exceptions=True
        )
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
    if ctx.pending or ctx.injections or cp.revision(ctx.connectors.get(slug)) != record["period_revision"]:
        raise ValueError("Read scope changed or batch paused")
    for i, total in enumerate(reference):
        if abs(sum(row[i] for row in groups.values()) - total) > Decimal("0.00001"):
            raise ValueError("Interval sums conflict with the full-range total. Verify metric grain and filters.")
    out = summarize(groups, plan, plan, (plan.end - plan.start).days + 1)
    out["reconciled"] = True
    out["full_period_totals"] = list(map(float, reference))
    return await publish(ctx, plan, [out], [record["source_tool"]], "summarize_periods")


def summary_tool(ctx):
    from langchain_core.tools import StructuredTool

    async def summarize_periods(**kwargs):
        try:
            return await from_summary(ctx, SummaryPlan.model_validate(kwargs))
        except (ValueError, KeyError, IndexError, TypeError, InvalidOperation) as exc:
            return {
                "error": str(exc)[:200],
                "next": "Use dated rows with analyze_periods or verify the original summary.",
            }

    return StructuredTool.from_function(
        coroutine=summarize_periods,
        name="summarize_periods",
        args_schema=SummaryPlan,
        description="Split one verified full-range summary into up to 16 calendar intervals, automatically rerun the authorized read with each date range, reconcile additive totals, compute changes, and optionally attach an HTML report. Call once instead of separate period reads.",
    )


def period_fields(action, args, raw):
    """Expose keys, never parameter values, for exact range binding."""
    from app.agent import arg_repair

    fields = arg_repair.inner(action, args)[1]
    dates = [k for k, v in fields.items() if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v)]
    paths = []

    def visit(node, prefix, depth):
        if depth > 4 or len(paths) >= 32:
            return
        if isinstance(node, dict):
            for key, child in list(node.items())[:48]:
                if isinstance(key, str) and re.fullmatch(r"[\w-]{1,60}", key):
                    visit(child, prefix + [key], depth + 1)
        elif type(node) in (int, float):
            paths.append(".".join(prefix))

    if len(dates) >= 2:
        visit(raw, [], 0)
    return {"date_arguments": dates, "numeric_paths": paths} if paths else {}
